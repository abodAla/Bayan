"""فهرس متجهات المستندات في PostgreSQL + pgvector (ADR-008) — البوابة الوحيدة.

يحل هذا الفهرس محل عميل Qdrant السابق بنفس عقد دورة الحياة:
  stage_points → verify_generation → activate_generation → retire_other_generations

كل نقطة تُخزَّن في ``bayan_ingestion.document_points`` بينما تبقى الحالة
المرجعية (documents/versions/chunks) في القاعدة نفسها. **البحث موثَّق بنيوياً**:
لا تُعاد أي نتيجة إلا عبر وصل (JOIN) مع الجيل المرجعي الحالي للمستند،
فيمتنع إرجاع حمولات قديمة أو عبثية من جيل فهرسة سابق — الضمان الذي كان
يتطلب تدقيقاً لاحقاً مع مخزن متجهات منفصل أصبح الآن جزءاً من الاستعلام.

قواعد العزل محفوظة حرفياً:
  - لا عملية دون TenantScope (منع افتراضي).
  - فلاتر المؤسسة والتصنيف الأمني داخل SQL نفسه، ثم تحقق صارم بعد القراءة.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from app.services.ingestion.exceptions import (
    CollectionConfigurationError,
    IndexVerificationError,
    TenantIsolationError,
    VectorDimensionError,
    VectorStoreError,
)
from app.services.ingestion.models import DocumentState, IndexedPoint, SearchHit
from app.services.ingestion.tenant_scope import TenantScope

_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS bayan_ingestion;

CREATE TABLE IF NOT EXISTS bayan_ingestion.document_points (
    point_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    document_id TEXT NOT NULL,
    version_id TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    indexing_key TEXT NOT NULL,
    indexing_status TEXT NOT NULL,
    security_level TEXT NOT NULL,
    embedding vector({dimensions}) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_document_points_scope
    ON bayan_ingestion.document_points (tenant_id, security_level, indexing_status);
CREATE INDEX IF NOT EXISTS idx_document_points_document
    ON bayan_ingestion.document_points (tenant_id, document_id, indexing_key);
CREATE INDEX IF NOT EXISTS idx_document_points_hnsw
    ON bayan_ingestion.document_points
    USING hnsw (embedding vector_cosine_ops);
"""

# فهرس المتجهات المرجعي: يعيد النتائج من الجيل الحالي فقط — الوصل نفسه
# يمنع أي نتيجة من إصدار سابق أو مستند مسحوب أو تصنيف خارج التفويض.
# ملاحظة عزل: التصنيف يُفلتر من جدول المستندات المرجعي (d.security_level)
# لا من عمود النقاط، فلا يستطيع فصل النقطة عن تصنيفها المرجعي تسريب المحتوى.
_SEARCH_SQL = """
SELECT p.point_id,
       1 - (p.embedding <=> %(query)s::vector) AS score,
       d.tenant_id, d.document_id, d.title, d.document_type, d.security_level,
       d.status AS document_status, d.source_reference AS document_source,
       v.version_id, v.version_no, v.indexing_key, v.file_hash,
       v.chunking_fingerprint, v.embedding_fingerprint,
       c.chunk_id, c.chunk_no, c.content, c.section, c.article_id,
       c.page_number, c.source_reference, c.content_hash, c.embedding_text_hash,
       c.start_offset, c.end_offset, c.point_identity_sha256
FROM bayan_ingestion.document_points p
JOIN bayan_ingestion.documents d
  ON d.tenant_id = p.tenant_id AND d.document_id = p.document_id
 AND d.status = 'indexed'
JOIN bayan_ingestion.document_versions v
  ON v.version_id = p.version_id AND v.tenant_id = d.tenant_id
 AND v.document_id = d.document_id AND v.indexing_key = p.indexing_key
 AND v.version_id = d.current_version_id AND v.indexing_key = d.current_indexing_key
JOIN bayan_ingestion.document_chunks c
  ON c.version_id = p.version_id AND c.chunk_id = p.chunk_id
WHERE p.tenant_id = %(tenant_id)s
  AND d.security_level = ANY(%(levels)s)
  AND p.indexing_status = 'ready'
ORDER BY p.embedding <=> %(query)s::vector
LIMIT %(top_k)s
"""

_SEARCH_GRANTED_SQL = _SEARCH_SQL.replace(
    "ORDER BY p.embedding",
    "  AND d.document_id = ANY(%(document_ids)s)\nORDER BY p.embedding",
)

# أعمدة الفهرس الفعلية — تحقق توافق الأبعاد دون حذف أو إعادة إنشاء.
_DIMENSION_PROBE_SQL = """
SELECT a.atttypmod
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'bayan_ingestion'
  AND c.relname = 'document_points'
  AND a.attname = 'embedding'
  AND a.attnum > 0
"""


def _vector_literal(vector: Sequence[float]) -> str:
    """تمثيل نصي للمتجه يقبله عامل ::vector بلا أي اعتماد حزمة إضافية."""
    return "[" + ",".join(f"{float(value):.17g}" for value in vector) + "]"


def _require_scope(scope: TenantScope) -> TenantScope:
    """لا عملية على الفهرس دون سياق مؤسسة — منع افتراضي (ADR-008)."""
    if not isinstance(scope, TenantScope):
        raise TenantIsolationError("سياق المؤسسة إلزامي لكل عملية فهرس")
    return scope


class PgVectorDocumentIndex:
    """واجهة pgvector وحيدة لخط المستندات، بمنع البحث غير المقيد."""

    def __init__(
        self,
        dsn: str,
        *,
        dimensions: int,
        upsert_batch_size: int = 64,
        max_retries: int = 1,
    ) -> None:
        if dimensions <= 0 or upsert_batch_size <= 0 or max_retries < 0:
            raise ValueError("invalid pgvector index configuration")
        self.dsn = dsn
        self.dimensions = dimensions
        self.upsert_batch_size = upsert_batch_size
        self.max_retries = max_retries

    # ------------------------------------------------------------------ DDL

    def _connect(self) -> Any:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:  # pragma: no cover — بيئة ناقصة
            raise VectorStoreError("برنامج اتصال PostgreSQL غير متاح") from exc
        try:
            return psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row)
        except Exception as exc:  # noqa: BLE001 — توحيد حد اتصال القاعدة
            raise VectorStoreError("تعذر الاتصال بقاعدة المنصة لفهرسة المستندات") from exc

    def ensure_compatible_collection(self) -> bool:
        """إنشاء المخطط عند غيابه والتحقق من أبعاد الموجود دون حذفه."""
        with self._wrap("تعذر تجهيز فهرس المستندات في pgvector") as connection:
            connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
            connection.execute("SELECT pg_advisory_xact_lock(83539250)")
            connection.execute(_SCHEMA.format(dimensions=self.dimensions))
            current = connection.execute(_DIMENSION_PROBE_SQL).fetchone()
            if current is not None:
                # atttypmod لعمود vector(N) يعيد N، و-1 تعني غير مقيد.
                actual = int(current["atttypmod"])
                if actual != self.dimensions:
                    raise CollectionConfigurationError(
                        "جدول document_points بأبعاد "
                        f"{actual} لا تطابق إعداد التضمين {self.dimensions}؛ "
                        "لن تُحذف أو يعاد إنشاؤها تلقائياً — أعد الفهرسة بعد توحيد الأبعاد"
                    )
            return True

    def has_schema(self) -> bool:
        """هل جُهِّز جدول النقاط أصلاً؟ (يمنع امتناع RAG قبل أول فهرسة)."""
        with self._wrap("تعذر فحص فهرس المستندات") as connection:
            row = connection.execute(
                """
                SELECT to_regclass('bayan_ingestion.document_points') AS reg
                """
            ).fetchone()
            return row is not None and row["reg"] is not None

    # ------------------------------------------------------- دورة الحياة

    def has_complete_generation(self, scope: TenantScope, state: DocumentState) -> bool:
        """إثبات أن جميع نقاط الحالة الحالية فقط موجودة وجاهزة للبحث."""

        if state.status != "indexed":
            return False
        with self._wrap("تعذر فحص مجموعة فهرسة المستندات") as connection:
            expected = {chunk.point_id for chunk in state.chunks}
            if not expected:
                return False
            rows = connection.execute(
                """
                SELECT point_id FROM bayan_ingestion.document_points
                WHERE tenant_id = %s AND document_id = %s
                  AND indexing_key = %s AND indexing_status = 'ready'
                """,
                (scope.tenant_id, state.document_id, state.indexing_key),
            ).fetchall()
            return {row["point_id"] for row in rows} == expected

    def fetch_vectors(
        self,
        scope: TenantScope,
        document_id: str,
        point_ids: Sequence[str],
    ) -> dict[str, list[float]]:
        """قراءة متجهات نقاط معلومة عبر فلتر المؤسسة والمستند."""

        _require_scope(scope)
        if not point_ids:
            return {}
        vectors: dict[str, list[float]] = {}
        with self._wrap("تعذر قراءة متجهات المستند") as connection:
            for batch in _batches(list(point_ids), 128):
                rows = connection.execute(
                    """
                    SELECT point_id, embedding::text AS embedding
                    FROM bayan_ingestion.document_points
                    WHERE tenant_id = %s AND document_id = %s
                      AND point_id = ANY(%s)
                    """,
                    (scope.tenant_id, document_id, batch),
                ).fetchall()
                for row in rows:
                    vector = _parse_vector(row["embedding"])
                    if vector is not None and len(vector) == self.dimensions:
                        vectors[row["point_id"]] = vector
        return vectors

    def stage_points(self, points: Sequence[IndexedPoint]) -> None:
        """كتابة جيل جديد بحالة staged؛ البحث لا يراه قبل التفعيل."""

        for point in points:
            if len(point.vector) != self.dimensions:
                raise VectorDimensionError("أبعاد نقطة الفهرس لا تطابق المخطط")
        with self._wrap("تعذر كتابة دفعة مقاطع إلى pgvector") as connection:
            for batch in _batches(list(points), self.upsert_batch_size):
                connection.cursor().executemany(
                    """
                    INSERT INTO bayan_ingestion.document_points (
                        point_id, tenant_id, document_id, version_id, chunk_id,
                        indexing_key, indexing_status, security_level, embedding
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'staged', %s, %s::vector)
                    ON CONFLICT (point_id) DO UPDATE SET
                        tenant_id = EXCLUDED.tenant_id,
                        document_id = EXCLUDED.document_id,
                        version_id = EXCLUDED.version_id,
                        chunk_id = EXCLUDED.chunk_id,
                        indexing_key = EXCLUDED.indexing_key,
                        indexing_status = 'staged',
                        security_level = EXCLUDED.security_level,
                        embedding = EXCLUDED.embedding
                    """,
                    [
                        (
                            point.point_id,
                            point.payload["tenant_id"],
                            point.payload["document_id"],
                            point.payload["version_id"],
                            point.payload["chunk_id"],
                            point.payload["indexing_key"],
                            point.payload["security_level"],
                            _vector_literal(point.vector),
                        )
                        for point in batch
                    ],
                )

    def verify_generation(
        self,
        scope: TenantScope,
        document_id: str,
        indexing_key: str,
        point_ids: Iterable[str],
        *,
        status: str,
    ) -> None:
        """التحقق الفعلي من اكتمال جيل قبل تغيير حالة القديم."""

        expected = set(point_ids)
        with self._wrap("تعذر التحقق من جيل الفهرسة الجديد") as connection:
            rows = connection.execute(
                """
                SELECT point_id FROM bayan_ingestion.document_points
                WHERE tenant_id = %s AND document_id = %s
                  AND indexing_key = %s AND indexing_status = %s
                """,
                (scope.tenant_id, document_id, indexing_key, status),
            ).fetchall()
        if {row["point_id"] for row in rows} != expected:
            raise IndexVerificationError("لم يكتمل التحقق من نقاط جيل الفهرسة الجديد")

    def activate_generation(
        self,
        scope: TenantScope,
        document_id: str,
        indexing_key: str,
    ) -> int:
        """تفعيل نقاط staged داخل نطاق المؤسسة والمستند والجيل فقط."""

        with self._wrap("تعذر تفعيل جيل الفهرسة الجديد") as connection:
            return int(
                connection.execute(
                    """
                    UPDATE bayan_ingestion.document_points
                    SET indexing_status = 'ready'
                    WHERE tenant_id = %s AND document_id = %s
                      AND indexing_key = %s AND indexing_status = 'staged'
                    """,
                    (scope.tenant_id, document_id, indexing_key),
                ).rowcount
            )

    def retire_other_generations(
        self,
        scope: TenantScope,
        document_id: str,
        current_indexing_key: str,
    ) -> int:
        """حذف كل أجيال المستند نفسه داخل المؤسسة بعد نجاح الجيل الحالي.

        الفلتر هنا بالـ``tenant_id`` والـ``document_id`` فقط، لأن معرف المستند
        مشتق من المؤسسة والمسار. لذلك لا يلزم أن يحمل الجيل القديم التصنيف
        الحالي؛ وقد يكون تصنيفه قديماً أو حتى غير معروف بعد تعرض الحمولة
        للعبث. لا يمكن أن يتجاوز الحذف حدود المؤسسة لأنه لا يطابق مستنداً آخر.
        """

        with self._wrap("تعذر تقاعد مقاطع الإصدار السابق") as connection:
            return int(
                connection.execute(
                    """
                    DELETE FROM bayan_ingestion.document_points
                    WHERE tenant_id = %s AND document_id = %s
                      AND indexing_key <> %s
                    """,
                    (scope.tenant_id, document_id, current_indexing_key),
                ).rowcount
            )

    def cleanup_staged_generation(
        self,
        scope: TenantScope,
        document_id: str,
        indexing_key: str,
    ) -> int:
        """تنظيف نقاط تحضير غير قابلة للبحث بعد فشل قابل لإعادة المحاولة."""

        with self._wrap("تعذر تنظيف جيل فهرسة غير مكتمل") as connection:
            return int(
                connection.execute(
                    """
                    DELETE FROM bayan_ingestion.document_points
                    WHERE tenant_id = %s AND document_id = %s
                      AND indexing_key = %s AND indexing_status = 'staged'
                    """,
                    (scope.tenant_id, document_id, indexing_key),
                ).rowcount
            )

    def withdraw_document(self, scope: TenantScope, document_id: str) -> int:
        """إزالة كل نقاط المستند داخل مؤسسته بغض النظر عن تصنيفاتها."""

        with self._wrap("تعذر سحب نقاط المستند") as connection:
            return int(
                connection.execute(
                    """
                    DELETE FROM bayan_ingestion.document_points
                    WHERE tenant_id = %s AND document_id = %s
                    """,
                    (scope.tenant_id, document_id),
                ).rowcount
            )

    # ---------------------------------------------------------------- البحث

    def search(
        self,
        scope: TenantScope,
        query_vector: list[float],
        *,
        top_k: int = 5,
        allowed_document_ids: frozenset[str] | None = None,
    ) -> list[SearchHit]:
        """بحث لا يقبل غياب TenantScope ويطبق الفلتر داخل SQL نفسه.

        النتائج موثَّقة بنيوياً: الوصل مع الجيل المرجعي الحالي يجعل أي صف
        قديم أو خارج التفويض غير قابل للإرجاع أصلاً، والحمولة تُبنى من
        أعمدة الجداول المرجعية لا من JSON مخزن قابل للعبث.
        """

        if not isinstance(scope, TenantScope):
            raise TenantIsolationError("البحث دون سياق مؤسسة ممنوع")
        if len(query_vector) != self.dimensions:
            raise VectorDimensionError("أبعاد متجه البحث لا تطابق المخطط")
        if top_k < 1 or top_k > 100:
            raise ValueError("top_k must be between 1 and 100")

        # None is reserved for the legacy development/maintenance path.
        # Institutional callers must pass an explicit immutable set.
        if allowed_document_ids is not None:
            if not isinstance(allowed_document_ids, frozenset) or any(
                not isinstance(doc_id, str) or not doc_id.strip()
                or doc_id != doc_id.strip()
                for doc_id in allowed_document_ids
            ):
                raise TenantIsolationError("Invalid explicit document grants")
            if not allowed_document_ids:
                return []

        parameters = {
            "query": _vector_literal(query_vector),
            "tenant_id": scope.tenant_id,
            "levels": sorted(scope.allowed_security_levels),
            "top_k": top_k,
        }
        statement = _SEARCH_SQL
        if allowed_document_ids is not None:
            statement = _SEARCH_GRANTED_SQL
            parameters["document_ids"] = sorted(allowed_document_ids)
        with self._wrap("تعذر البحث في فهرس المستندات") as connection:
            rows = connection.execute(statement, parameters).fetchall()

        hits: list[SearchHit] = []
        for row in rows:
            # تحقق صارم بعد القراءة — دفاع في العمق فوق فلتر SQL
            if row["tenant_id"] != scope.tenant_id:
                raise TenantIsolationError("أعاد الفهرس نتيجة خارج نطاق المؤسسة")
            if row["security_level"] not in scope.allowed_security_levels:
                raise TenantIsolationError("أعاد الفهرس تصنيفاً خارج نطاق التفويض")
            if allowed_document_ids is not None and row["document_id"] not in allowed_document_ids:
                raise TenantIsolationError("أعاد الفهرس مستندًا خارج المنح المحددة")
            hits.append(
                SearchHit(
                    point_id=str(row["point_id"]),
                    score=float(row["score"]),
                    payload=_authoritative_payload(row),
                )
            )
        return hits

    def count(self, scope: TenantScope) -> int:
        """إحصاء جاهز للبحث داخل مؤسسة وتصنيفات مفوضة فقط (من المرجع)."""

        _require_scope(scope)
        with self._wrap("تعذر إحصاء نقاط فهرس المستندات") as connection:
            return int(
                connection.execute(
                    """
                    SELECT COUNT(*) AS total
                    FROM bayan_ingestion.document_points p
                    JOIN bayan_ingestion.documents d
                      ON d.tenant_id = p.tenant_id AND d.document_id = p.document_id
                     AND d.status = 'indexed' AND d.security_level = ANY(%s)
                    WHERE p.tenant_id = %s AND p.indexing_status = 'ready'
                    """,
                    (sorted(scope.allowed_security_levels), scope.tenant_id),
                ).fetchone()["total"]
            )

    def count_all(self) -> int:
        """إجمالي صفوف النقاط — مقياس تشغيلي لصفحة حالة التطوير فقط.

        ليس بوابة بحث: لا يكشف أي محتوى أو نطاق مستأجر، عدد صفوف فحسب.
        """

        with self._wrap("تعذر إحصاء نقاط فهرس المستندات") as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) AS total FROM bayan_ingestion.document_points"
                ).fetchone()["total"]
            )

    def delete_points(self, scope: TenantScope, point_ids: Sequence[str]) -> int:
        """حذف مباشر مقيد بفلتر المؤسسة والمعرفات داخل القاعدة نفسها."""

        _require_scope(scope)
        if not point_ids:
            return 0
        with self._wrap("تعذر حذف نقاط المستند") as connection:
            return int(
                connection.execute(
                    """
                    DELETE FROM bayan_ingestion.document_points
                    WHERE tenant_id = %s AND point_id = ANY(%s)
                    """,
                    (scope.tenant_id, list(point_ids)),
                ).rowcount
            )

    # --------------------------------------------------------------- مساعدات

    def _connect_with_retry(self) -> Any:
        """فتح اتصال جديد مع إعادة محاولة محدودة عند الفشل العابر."""
        last_error: Exception | None = None
        for _attempt in range(self.max_retries + 1):
            try:
                return self._connect()
            except VectorStoreError as exc:
                last_error = exc
        raise VectorStoreError("تعذر الاتصال بقاعدة المنصة لفهرسة المستندات") from last_error

    def _wrap(self, error_message: str):
        """فتح اتصال مع إدارة معاملة موحدة — سياق يُغلق دائماً.

        نجاح الكتلة يرتبط (commit)، وأي استثناء يتراجع (rollback) ثم يُغلَّف
        VectorStoreError — ما عدا أخطاء العقد (أبعاد/عزل) فترمى كما هي.
        """
        import contextlib

        @contextlib.contextmanager
        def _managed():
            connection = self._connect_with_retry()
            try:
                yield connection
                connection.commit()
            except Exception as exc:  # noqa: BLE001 — توحيد أخطاء المخزن
                connection.rollback()
                if isinstance(exc, (VectorStoreError, TenantIsolationError)):
                    raise
                raise VectorStoreError(error_message) from exc
            finally:
                connection.close()

        return _managed()


def _parse_vector(literal: str) -> list[float] | None:
    """تحويل تمثيل pgvector النصي '[a,b,c]' إلى قائمة أعداد عائمة."""
    try:
        return [float(value) for value in literal.strip("[]").split(",") if value]
    except (TypeError, ValueError):
        return None


def _authoritative_payload(row: Any) -> dict[str, Any]:
    """بناء حمولة SearchHit من أعمدة الجداول المرجعية وحدها.

    تُطابق الحقول نفسها التي يبنيها خط الفهرسة (pipeline._prepare_points)
    حتى يبقى مستهلكو الحمولة (RAG والفهرس التطويري والاختبارات) كما هم.
    """
    return {
        # حقول التوافق المعتمدة في Issue #7 والواجهة الحالية.
        "tenant": row["tenant_id"],
        "document": row["title"],
        "version": row["version_no"],
        "section": row["section"],
        "classification": row["security_level"],
        "text": row["content"],
        "source_file": row["document_source"],
        # الحقول القانونية في تصميم الفصل الرابع.
        "tenant_id": row["tenant_id"],
        "document_id": row["document_id"],
        "version_id": row["version_id"],
        "chunk_id": row["chunk_id"],
        "page_number": row["page_number"],
        "security_level": row["security_level"],
        # التتبع والتزايدية والاستشهاد دون اختلاق رقم صفحة.
        "title": row["title"],
        "document_type": row["document_type"],
        "document_status": row["document_status"],
        "version_no": row["version_no"],
        "chunk_no": row["chunk_no"],
        "content": row["content"],
        "article_id": row["article_id"],
        "start_offset": row["start_offset"],
        "end_offset": row["end_offset"],
        "source_reference": row["source_reference"],
        "file_hash": row["file_hash"],
        "content_hash": row["content_hash"],
        "embedding_text_hash": row["embedding_text_hash"],
        "document_identity_sha256": row["document_id"],
        "version_identity_sha256": row["version_id"],
        "chunk_identity_sha256": row["chunk_id"],
        "point_identity_sha256": row["point_identity_sha256"],
        "chunking_fingerprint": row["chunking_fingerprint"],
        "embedding_fingerprint": row["embedding_fingerprint"],
        "indexing_key": row["indexing_key"],
        "indexing_status": "ready",
    }


def _batches(values: Sequence[Any], size: int) -> Iterable[Sequence[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]
