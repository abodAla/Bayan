"""خدمة سجل المحادثات — بوابة موحدة فوق المستودع مع تحقق النطاق المزدوج."""

from __future__ import annotations

from typing import Any

from app.core.config import get_settings
from app.core.logging import logger

from .repository import (
    ChatHistoryRepository,
    InMemoryChatHistoryRepository,
    PostgresChatHistoryRepository,
)

_MAX_TITLE_LEN = 200
_MAX_CONTENT_LEN = 20_000


class ChatHistoryError(RuntimeError):
    """خطأ منضبط برسالة عربية ورمز."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ChatHistoryService:
    """كل عملية مقيدة بـ (المستأجر، المستخدم) — لا استثناء في أي مسار."""

    def __init__(self, *, repository: ChatHistoryRepository):
        self._repository = repository

    # ---------------------------------------------------------------- الإنشاء

    def create_conversation(
        self, *, tenant_id: str, user_id: str, title: str = "",
        conversation_id: str = "",
    ) -> dict[str, Any]:
        self._require_scope(tenant_id, user_id)
        cleaned_title = str(title or "").strip()[:_MAX_TITLE_LEN]
        return self._repository.create_conversation(
            tenant_id=tenant_id,
            user_id=user_id,
            title=cleaned_title,
            conversation_id=conversation_id or "",
        )

    def append_message(
        self, *,
        tenant_id: str,
        user_id: str,
        conversation_id: str,
        role: str,
        content: str,
        agent_route: str = "",
        sql_query: str = "",
    ) -> dict[str, Any]:
        self._require_scope(tenant_id, user_id)
        if role not in ("user", "assistant"):
            raise ChatHistoryError("invalid_role", "دور الرسالة غير معروف.")
        cleaned = str(content or "").strip()
        if not cleaned:
            raise ChatHistoryError("empty_content", "نص الرسالة فارغ.")
        return self._repository.append_message(
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            content=cleaned[:_MAX_CONTENT_LEN],
            agent_route=str(agent_route or "")[:120],
            sql_query=str(sql_query or "")[:8000],
        )

    # ---------------------------------------------------------------- القراءة

    def list_conversations(
        self, *, tenant_id: str, user_id: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        self._require_scope(tenant_id, user_id)
        return self._repository.list_conversations(
            tenant_id=tenant_id, user_id=user_id, limit=limit
        )

    def get_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> dict[str, Any]:
        self._require_scope(tenant_id, user_id)
        record = self._repository.get_conversation(
            tenant_id=tenant_id, user_id=user_id, conversation_id=conversation_id
        )
        if record is None:
            raise ChatHistoryError(
                "not_found", "المحادثة غير موجودة أو لا تخص هذا المستخدم."
            )
        return record

    def delete_conversation(
        self, *, tenant_id: str, user_id: str, conversation_id: str
    ) -> bool:
        self._require_scope(tenant_id, user_id)
        deleted = self._repository.delete_conversation(
            tenant_id=tenant_id, user_id=user_id, conversation_id=conversation_id
        )
        if not deleted:
            raise ChatHistoryError(
                "not_found", "المحادثة غير موجودة أو لا تخص هذا المستخدم."
            )
        return True

    @staticmethod
    def _require_scope(tenant_id: str, user_id: str) -> None:
        if not str(tenant_id or "").strip() or not str(user_id or "").strip():
            raise ChatHistoryError(
                "identity_required", "السجل الخادمي يفرض هوية (مستأجر + مستخدم)."
            )


_service: ChatHistoryService | None = None


def reset_chat_history_service() -> None:
    """إعادة بناء الخدمة المشتركة في الاختبار التالي — للاختبارات المعزولة."""
    global _service  # noqa: PLW0603
    _service = None


def get_chat_history_service() -> ChatHistoryService:
    """خدمة مشتركة — Postgres الرسمية، أو ذاكرة عند غياب رابط القاعدة (اختبارات)."""
    global _service  # noqa: PLW0603 — نسخة واحدة مشتركة كنمط المصادقة
    if _service is None:
        database_url = (get_settings().database_url or "").strip()
        if database_url.startswith(("postgresql://", "postgres://")):
            repository: ChatHistoryRepository = PostgresChatHistoryRepository(
                database_url=database_url
            )
        else:
            logger.warning(
                "سجل المحادثات يعمل بمستودع الذاكرة (لا قاعدة منصة صالحة) — "
                "بيانات تجريبية فقط"
            )
            repository = InMemoryChatHistoryRepository()
        _service = ChatHistoryService(repository=repository)
    return _service
