"""UC-06. Tenant and actor are always derived from a live server session."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.api.v1.endpoints.auth import _get_auth_service, _require_principal
from app.api.v1.endpoints.users import _PrivateValidationRoute
from app.services.audit.models import AuditEvent, AuditFilters
from app.services.audit.repository import AuditUnavailable
from app.services.audit.service import export_csv
from app.services.onboarding.governance.identity import (
    AuthorizationError,
    Principal,
    enforce_tenant_header,
)

router = APIRouter(prefix="/audit", tags=["التدقيق"], route_class=_PrivateValidationRoute)
Identity = Annotated[Principal, Depends(_require_principal)]
Filters = Annotated[AuditFilters, Query()]


def _page(request: Request, principal: Principal, filters: AuditFilters, *, export: bool):
    try:
        enforce_tenant_header(principal.tenant_id, request.headers.get("x-bayan-tenant-id"))
        service = _get_auth_service(request).audit_service()
        events, boundary = service.read(principal, filters, export=export)
    except AuthorizationError as error:
        code = 401 if error.code == "identity_required" else 403
        raise HTTPException(code, detail="لا تملك صلاحية الوصول إلى سجل التدقيق.") from None
    except AuditUnavailable:
        raise HTTPException(503, detail="سجل التدقيق غير متاح مؤقتًا.") from None
    return events, {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Audit-As-Of": boundary.isoformat(),
    }


@router.get("")
def list_audit(
    request: Request, response: Response, principal: Identity, filters: Filters,
) -> list[AuditEvent]:
    events, headers = _page(request, principal, filters, export=False)
    response.headers.update(headers)
    return events


@router.get("/export.csv")
def export_audit(request: Request, principal: Identity, filters: Filters) -> Response:
    events, headers = _page(request, principal, filters, export=True)
    headers["Content-Disposition"] = 'attachment; filename="bayan-audit.csv"'
    return Response(content=export_csv(events), media_type="text/csv", headers=headers)
