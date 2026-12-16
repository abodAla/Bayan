"""Tenant-scoped member administration (UC-04 / FR-02, FR-04).

The router is already registered by ADR-011; identity always comes from the
validated session. No tenant or permission can be assigned by request data.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.auth import _get_auth_service, _require_principal
from app.services.audit.repository import AuditUnavailable
from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.member_repository import MemberConflictError, MemberIntegrityError
from app.services.auth.members import CatalogScopeUnavailable, MemberNotFoundError, MemberService
from app.services.auth.repository import AuthSchemaConflictError
from app.services.auth.schemas import MemberCreate, MemberResponse, MemberUpdate
from app.services.auth.tenant_scope import TenantContext
from app.services.onboarding.governance.identity import (
    AuthorizationError,
    Principal,
    enforce_tenant_header,
)


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


class _PrivateValidationRoute(APIRoute):
    """Never return raw request values (including passwords) in validation errors."""

    def get_route_handler(self):
        original = super().get_route_handler()
        event_type = {
            "list_members": "member.list", "create_member": "member.create",
            "update_member": "member.update", "list_audit": "audit.read",
            "export_audit": "audit.export",
        }.get(self.endpoint.__name__)

        async def handler(request: Request):
            try:
                return await original(request)
            except HTTPException as error:
                principal = getattr(request.state, "principal", None)
                if error.status_code == 403 and principal is not None and event_type:
                    context = TenantContext.from_principal(principal)
                    events = _get_auth_service(request).audit_service().events
                    try:
                        await run_in_threadpool(events.record, context, event_type, "denied")
                    except AuditUnavailable:
                        raise _error(503, "audit_unavailable", "تعذر تسجيل العملية.") from None
                raise
            except RequestValidationError:
                raise _error(422, "invalid_request", "بيانات الطلب غير صالحة.") from None

        return handler


router = APIRouter(
    prefix="/users", tags=["إدارة المستخدمين والأدوار"], route_class=_PrivateValidationRoute,
)


@contextmanager
def _member_errors():
    try:
        yield
    except AuthorizationError as exc:
        code = 401 if exc.code == "identity_required" else 403
        raise _error(code, exc.code, "العملية غير مصرح بها.") from None
    except MemberNotFoundError:
        raise _error(404, "member_not_found", "العضو غير موجود داخل المؤسسة.") from None
    except MemberConflictError:
        raise _error(409, "member_conflict", "تعذر إنشاء العضو أو تحديثه.") from None
    except (
        CatalogScopeUnavailable, MemberIntegrityError, AuthSchemaConflictError, AuditUnavailable,
    ):
        raise _error(503, "member_service_unavailable", "الخدمة غير متاحة مؤقتاً.") from None
    except ValueError:
        raise _error(422, "invalid_member", "بيانات العضو أو المشاهد غير صالحة.") from None
    except Exception as exc:
        # Do not expose database diagnostics or credential-bearing exceptions.
        from psycopg import Error as DatabaseError

        if isinstance(exc, DatabaseError):
            raise _error(503, "member_service_unavailable", "الخدمة غير متاحة مؤقتاً.") from None
        raise


def _member_principal(
    request: Request, principal: Annotated[Principal, Depends(_require_principal)],
) -> Principal:
    with _member_errors():
        AuthorizationEngine().require_member_access(principal, principal.tenant_id)
        enforce_tenant_header(principal.tenant_id, request.headers.get("x-bayan-tenant-id"))
        return principal


def _member_service(request: Request) -> MemberService:
    with _member_errors():
        return _get_auth_service(request).member_service()


MemberPrincipal = Annotated[Principal, Depends(_member_principal)]
Members = Annotated[MemberService, Depends(_member_service)]


@router.get("", response_model=list[MemberResponse])
def list_members(
    principal: MemberPrincipal, service: Members,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> list[MemberResponse]:
    with _member_errors():
        return [
            MemberResponse.from_record(member)
            for member in service.list_members(principal, limit=limit, offset=offset)
        ]


@router.post("", response_model=MemberResponse, status_code=201)
def create_member(
    payload: MemberCreate, principal: MemberPrincipal, service: Members,
) -> MemberResponse:
    with _member_errors():
        member = service.create_member(
            principal, email=payload.email, display_name=payload.display_name,
            password=payload.password.get_secret_value(), role=payload.role,
            allowed_views=tuple(payload.allowed_views),
        )
        return MemberResponse.from_record(member)


@router.patch("/{user_id}", response_model=MemberResponse)
def update_member(
    user_id: Annotated[str, Path(min_length=1, max_length=200)],
    payload: MemberUpdate, principal: MemberPrincipal, service: Members,
) -> MemberResponse:
    with _member_errors():
        member = service.update_member(
            principal, user_id, role=payload.role,
            allowed_views=None if payload.allowed_views is None else tuple(payload.allowed_views),
            is_active=payload.is_active,
        )
        return MemberResponse.from_record(member)
