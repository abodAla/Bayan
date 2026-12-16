"""حد معدل الطلبات — Redis عند توفره، وذاكرة محلية كارتداد آمن.

الاستخدام (توصية التقرير — الفصل الثامن): تسجيل الدخول والمحادثة معاً.
Redis موجود في المكدس معلناً لهذا الغرض؛ عند غيابه (تطوير محلي بلا
بنية) يعمل حد الذاكرة بنفس الدلالات — تناسق السلوك أهم من تخزينه.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Optional

from app.core.config import get_settings
from app.core.logging import logger

_MAX_MEMORY_KEYS = 100_000  # سقف أمان لمخزن الذاكرة


class RateLimitExceeded(Exception):
    """تجاوز الحد — يحمل مهلة الانتظار بالثواني."""

    def __init__(self, retry_after: int):
        super().__init__(f"تجاوز حد المعدل — أعد المحاولة بعد {retry_after} ثانية")
        self.retry_after = max(1, int(retry_after))


class _MemoryWindow:
    """نافذة منزلقة داخلية لكل مفتاح — بلا أي اعتماد خارجي."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str, *, limit: int, window_secs: int) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits[key]
            cutoff = now - window_secs
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window_secs - (now - bucket[0])))
                return False, retry_after
            bucket.append(now)
            if len(self._hits) > _MAX_MEMORY_KEYS:  # تنظيف دفاعي نادر
                stale = [k for k, v in self._hits.items() if not v]
                for k in stale:
                    self._hits.pop(k, None)
            return True, 0


class RateLimiter:
    """حد معدل بنافذة منزلقة — Redis إن توفر، وإلا الذاكرة."""

    def __init__(self, *, redis_client=None):
        self._redis = redis_client
        self._memory = _MemoryWindow()

    @classmethod
    def from_settings(cls) -> "RateLimiter":
        """بناء الحد من الإعدادات — يحاول Redis مرة واحدة ويرتد للذاكرة."""
        url = (get_settings().redis_url or "").strip()
        if url.startswith("redis://"):
            try:
                import redis  # noqa: PLC0415 — استيراد كسول: حزمة تطوير اختيارية

                client = redis.Redis.from_url(url, socket_connect_timeout=1)
                client.ping()
                return cls(redis_client=client)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "تعذر الاتصال بـ Redis (%s) — حد المعدل يعمل بمستودع الذاكرة",
                    type(exc).__name__,
                )
        return cls()

    def check(self, key: str, *, limit: int, window_secs: int) -> None:
        """تسجيل محاولة ورفضها بـ RateLimitExceeded عند تجاوز الحد.

        المفتاح مسؤولية المستدعِي (مثال: f"login:{ip}:{email}").
        """
        if not str(key or "").strip():
            return  # بلا مفتاح لا يوجد حد (فتحة استدعاءات النظام الداخلية)
        if self._redis is not None:
            self._check_redis(key, limit=limit, window_secs=window_secs)
            return
        allowed, retry_after = self._memory.hit(
            key, limit=limit, window_secs=window_secs
        )
        if not allowed:
            raise RateLimitExceeded(retry_after)

    def _check_redis(self, key: str, *, limit: int, window_secs: int) -> None:
        redis_key = f"bayan:rl:{key}"
        now = time.time()
        try:
            self._redis.zremrangebyscore(redis_key, 0, now - window_secs)
            size = int(self._redis.zcard(redis_key) or 0)
            if size >= limit:
                oldest = self._redis.zrange(redis_key, 0, 0, withscores=True)
                retry_after = window_secs
                if oldest:
                    retry_after = max(1, int(window_secs - (now - oldest[0][1])))
                raise RateLimitExceeded(retry_after)
            self._redis.zadd(redis_key, {f"{now}:{time.monotonic_ns()}": now})
            self._redis.expire(redis_key, window_secs * 2)
        except RateLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — فشل Redis لا يوقف الخدمة
            logger.warning("فشل حد المعدل عبر Redis (%s) — مسموح مؤقتاً",
                           type(exc).__name__)


_limiter: Optional[RateLimiter] = None


def reset_rate_limiter() -> None:
    """نسيان النسخة المشتركة — للاختبارات المعزولة حصراً."""
    global _limiter  # noqa: PLW0603
    _limiter = None


def get_rate_limiter() -> RateLimiter:
    """نسخة مشتركة — تُبنى مرة واحدة من الإعدادات."""
    global _limiter  # noqa: PLW0603
    if _limiter is None:
        _limiter = RateLimiter.from_settings()
    return _limiter
