"""Authorize each audit page against live membership and record the access itself."""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timezone
from time import perf_counter

from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.member_repository import TenantMemberRepository
from app.services.auth.roles import ORG_ADMIN_ROLES, PERMISSION_AUDIT_EXPORT, PERMISSION_AUDIT_READ
from app.services.onboarding.governance.identity import AuthorizationError, Principal

from .models import AuditEvent, AuditFilters
from .repository import AuditRepository, AuditUnavailable


class AuditService:
    def __init__(self, auth):
        self._members = TenantMemberRepository(auth)
        self.events = AuditRepository(auth)

    def read(
        self, principal: Principal, filters: AuditFilters, *, export: bool = False,
    ) -> tuple[list[AuditEvent], datetime]:
        started = perf_counter()
        permission = PERMISSION_AUDIT_EXPORT if export else PERMISSION_AUDIT_READ
        context = AuthorizationEngine().require(principal, principal.tenant_id, permission)
        if len(context.roles) != 1 or not context.roles.issubset(ORG_ADMIN_ROLES):
            raise AuthorizationError("permission_denied", "دور إداري واحد مطلوب.")
        try:
            with self._members._transaction(context, permission=permission) as (cur, actor):
                now = datetime.now(timezone.utc)
                page = self.events._page(cur, actor, filters, now)
                self.events.record(
                    actor, "audit.export" if export else "audit.read", "allowed",
                    cursor=cur, rows_count=len(page), started=started,
                )
                return page, filters.bounds(now)[1]
        except AuthorizationError:
            raise
        except Exception:
            raise AuditUnavailable() from None


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def export_csv(events: list[AuditEvent]) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    columns = tuple(AuditEvent.model_fields)
    writer.writerow(columns)
    for event in events:
        row = event.model_dump(mode="json")
        writer.writerow([_cell(row[name]) for name in columns])
    return stream.getvalue().encode("utf-8-sig")
