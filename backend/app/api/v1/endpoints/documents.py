"""بوابة إدارة المستندات: ملكية من الجلسة، ومسارات رفع لا تكتب ملفات المستخدم."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.api.v1.endpoints.auth import _require_principal
from app.core.logging import logger
from app.services.ingestion.exceptions import (
    ChunkingError,
    CollectionConfigurationError,
    DocumentLoadError,
    DocumentNotFoundError,
    DocumentTooLargeError,
    EmbeddingError,
    IngestionError,
    RepositoryError,
    TenantScopeError,
    UnsupportedDocumentTypeError,
    VectorStoreError,
)
from app.services.ingestion.loader import (
    BINARY_UPLOAD_MEDIA_TYPE,
    MAX_TXT_BYTES,
    UPLOAD_SECURITY_LEVEL,
    UploadDocumentLoader,
)
from app.services.ingestion.models import (
    PUBLIC_SECURITY_LEVELS,
    DocumentSummary,
)
from app.services.ingestion.runtime import (
    build_persistent_pipeline,
    default_state_repository,
)
from app.services.ingestion.tenant_scope import TenantScope
from app.services.onboarding.governance.identity import (
    AuthorizationError,
    Principal,
    enforce_tenant_header,
)

router = APIRouter(
    prefix="/documents",
    tags=["المستندات"],
    responses={
        401: {"description": "يلزم رمز جلسة صالح في Authorization: Bearer"},
        403: {"description": "نطاق المستأجر أو الدور لا يسمح بهذه العملية"},
        503: {"description": "خدمة الفهرسة أو مخزن المستندات غير متاح مؤقتاً"},
    },
)

_CONTENT_TYPES = UploadDocumentLoader.media_types
_DOCUMENT_MANAGER_ROLES = frozenset({"platform_admin", "owner", "admin", "analyst"})
_DOCUMENT_UPLOAD_PERMISSION = "documents.upload"
_MANAGED_LEVELS = PUBLIC_SECURITY_LEVELS | {UPLOAD_SECURITY_LEVEL}
# تصنيفات الرفع المتاحة للمشغل: عام (يستجيب في المحادثة) أو داخلي (إداري فقط)
_UPLOAD_LEVELS = frozenset({"عام", UPLOAD_SECURITY_LEVEL})


def _can_manage_documents(principal: Principal) -> bool:
    return bool(
        principal.roles & _DOCUMENT_MANAGER_ROLES
        or _DOCUMENT_UPLOAD_PERMISSION in principal.permissions
    )


def _document_scope(
    request: Request,
    principal: Annotated[Principal, Depends(_require_principal)],
) -> TenantScope:
    try:
        levels = PUBLIC_SECURITY_LEVELS
        if _can_manage_documents(principal):
            levels = _MANAGED_LEVELS
        scope = TenantScope(principal.tenant_id, levels)
        if scope.tenant_id != principal.tenant_id:
            raise TenantScopeError("معرّف المستأجر في الجلسة غير معياري")
        # الترويسة تتحقق من اتساق النطاق ولا تحدد هوية المؤسسة.
        enforce_tenant_header(scope.tenant_id, request.headers.get("x-bayan-tenant-id"))
        return scope
    except (TenantScopeError, AuthorizationError) as exc:
        raise HTTPException(403, detail="نطاق المستأجر غير مصرح به") from exc


def _manager_scope(
    scope: Annotated[TenantScope, Depends(_document_scope)],
    principal: Annotated[Principal, Depends(_require_principal)],
) -> TenantScope:
    if not _can_manage_documents(principal):
        raise HTTPException(403, detail="إدارة المستندات تتطلب صلاحية إدارة أو رفع المستندات")
    return scope


@contextmanager
def _handle_ingestion_errors() -> Iterator[None]:
    try:
        yield
    except DocumentTooLargeError as exc:
        raise HTTPException(413, detail=str(exc)) from exc
    except UnsupportedDocumentTypeError as exc:
        raise HTTPException(415, detail=str(exc)) from exc
    except (DocumentLoadError, ChunkingError) as exc:
        raise HTTPException(422, detail=str(exc)) from exc
    except (DocumentNotFoundError, TenantScopeError) as exc:
        raise HTTPException(404, detail="المستند غير موجود داخل النطاق المصرح") from exc
    except CollectionConfigurationError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except (EmbeddingError, VectorStoreError, RepositoryError) as exc:
        logger.warning("خدمة إدارة المستندات غير متاحة: %s", type(exc).__name__)
        raise HTTPException(503, detail="خدمة إدارة المستندات غير متاحة مؤقتاً") from exc
    except IngestionError as exc:
        logger.error("تعذرت عملية المستندات: %s", type(exc).__name__)
        raise HTTPException(500, detail="تعذرت عملية المستندات") from exc


@router.get("")
def list_documents(
    scope: Annotated[TenantScope, Depends(_document_scope)],
) -> list[DocumentSummary]:
    """سرد حالة المستندات المصرح بها دون نصوصها أو مواقع تخزينها."""

    with _handle_ingestion_errors():
        return default_state_repository().list_documents(scope)


@router.post(
    "/upload",
    status_code=201,
    responses={
        409: {"description": "إعداد فهرس pgvector لا يطابق إعداد التضمين"},
        413: {"description": "حجم الملف أو حدود الاستخراج النصي غير مقبولة"},
        415: {"description": "نوع الملف غير مدعوم أو القارئ الاختياري غير متاح"},
        422: {
            "description": "معاملات أو محتوى غير صالح، أو ملف بلا نص قابل للاستخراج",
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            # يُعرّف FastAPI هذا المخطط لمسار DELETE ذي معامل المسار.
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                            {
                                "type": "object",
                                "required": ["detail"],
                                "properties": {"detail": {"type": "string"}},
                            },
                        ],
                    },
                },
            },
        },
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                media_type: {"schema": {"type": "string", "format": "binary"}}
                for media_type in _CONTENT_TYPES
            },
        },
    },
)
async def upload_document(
    request: Request,
    scope: Annotated[TenantScope, Depends(_manager_scope)],
    filename: Annotated[str, Query(min_length=1, max_length=250)],
    security_level: Annotated[str, Query()] = "عام",
) -> DocumentSummary:
    """رفع TXT أو DOCX أو PDF نصي (عند توفر القارئ)؛ الاسم في معامل filename.

    ``security_level`` يحدد قابلية الاسترجاع: عام (افتراضي) = يستجيب في
    المحادثة، داخلي = مرئي للإدارة فقط.
    """

    if security_level not in _UPLOAD_LEVELS:
        raise HTTPException(422, detail="التصنيف المتاح للرفع: عام أو داخلي")
    header = request.headers.get("content-type", BINARY_UPLOAD_MEDIA_TYPE)
    media_type = header.split(";", 1)[0].strip().lower()
    if media_type not in _CONTENT_TYPES:
        raise HTTPException(415, detail="أرسل بايتات الملف مباشرة دون ترميز نموذج رفع")
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_TXT_BYTES:
            raise HTTPException(413, detail="حجم ملف المستند يتجاوز الحد المسموح")
        data.extend(part)
    with _handle_ingestion_errors():
        return await run_in_threadpool(
            _index_upload, scope, filename, bytes(data), media_type, security_level
        )


def _index_upload(
    scope: TenantScope, filename: str, data: bytes, media_type: str, security_level: str
) -> DocumentSummary:
    document = UploadDocumentLoader().load_upload(
        filename,
        data,
        scope=scope,
        media_type=media_type,
        security_level=security_level,
    )
    repository = default_state_repository()
    pipeline = build_persistent_pipeline(repository)
    pipeline.index.ensure_compatible_collection()
    pipeline.ingest_document(document)
    state = repository.get(scope.tenant_id, document.document_id)
    if state is None or state.status != "indexed":
        raise RepositoryError("لا توجد حالة فهرسة مؤكدة للمستند")
    return DocumentSummary.from_state(state)


@router.delete(
    "/{doc_id}",
    status_code=204,
    responses={404: {"description": "المستند غير موجود داخل النطاق المصرح"}},
)
def delete_document(
    doc_id: Annotated[str, Path(pattern=r"^[a-f0-9]{64}$")],
    scope: Annotated[TenantScope, Depends(_manager_scope)],
) -> Response:
    """سحب المستند وكل نقاطه بعد التحقق من ملكيته وتصنيفه."""

    with _handle_ingestion_errors():
        repository = default_state_repository()
        build_persistent_pipeline(repository).withdraw(scope, doc_id)
    return Response(status_code=204)
