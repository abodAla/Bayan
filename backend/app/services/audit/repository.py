"""Append and read events on the same platform database as the authenticated session."""

from __future__ import annotations

from datetime import datetime
from time import perf_counter
from uuid import UUID

from psycopg.types.json import Jsonb

from app.services.auth.repository import InMemoryAuthRepository, PostgresAuthRepository
from app.services.auth.tenant_scope import TenantContext

from .models import AuditEvent, AuditFilters, Decision, EventType, TraceStep

AUDIT_SCHEMA = """
CREATE TABLE IF NOT EXISTS bay_audit_logs (
    event_id UUID PRIMARY KEY,
    occurred_at TIMESTAMPTZ NOT NULL,
    tenant_id TEXT NOT NULL CHECK (tenant_id <> ''),
    actor TEXT NOT NULL CHECK (actor <> ''),
    event_type TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('allowed','denied','rejected','failed','cancelled')),
    request_id UUID,
    target_user_id TEXT,
    sql_query TEXT,
    rows_count BIGINT NOT NULL CHECK (rows_count >= 0),
    duration_ms BIGINT NOT NULL CHECK (duration_ms >= 0),
    agent_trace JSONB NOT NULL CHECK (jsonb_typeof(agent_trace) = 'array')
);
CREATE INDEX IF NOT EXISTS bay_audit_scope_time
    ON bay_audit_logs (tenant_id, occurred_at DESC, event_id DESC);
CREATE INDEX IF NOT EXISTS bay_audit_actor_time
    ON bay_audit_logs (tenant_id, actor, occurred_at DESC);
"""

_COLUMNS = tuple(AuditEvent.model_fields)
_NAMES = ", ".join(_COLUMNS)
_INSERT = f"INSERT INTO bay_audit_logs ({_NAMES}) VALUES ({', '.join(['%s'] * len(_COLUMNS))})"


class AuditUnavailable(RuntimeError):
    """Do not include platform errors in responses or prompts."""


class AuditRepository:
    def __init__(self, auth: PostgresAuthRepository | InMemoryAuthRepository):
        self._auth = auth

    def record(
        self, context: TenantContext, event_type: EventType, decision: Decision, *,
        cursor=None, target_user_id: str | None = None, request_id: UUID | None = None,
        plan=None, rows_count: int = 0, started: float | None = None,
        agent_trace: tuple[TraceStep, ...] = (),
    ) -> None:
        # SQL comes exclusively from the compiler's de-identified audit projection.
        if not isinstance(context, TenantContext):
            raise TypeError("Authenticated context required")
        event = AuditEvent(
            tenant_id=context.tenant_id, actor=context.user_id, event_type=event_type,
            decision=decision, request_id=request_id, target_user_id=target_user_id,
            sql_query=plan.audit_sql if plan is not None else None, rows_count=rows_count,
            duration_ms=int((perf_counter() - started) * 1000) if started is not None else 0,
            agent_trace=agent_trace,
        )
        if isinstance(self._auth, InMemoryAuthRepository):
            with self._auth._lock:
                self._auth._audit_logs.append(event)
            return
        values = event.model_dump()
        values["agent_trace"] = Jsonb(values["agent_trace"])
        params = tuple(values[name] for name in _COLUMNS)
        try:
            if cursor is not None:
                cursor.execute(_INSERT, params)
            else:
                self._auth.ensure_schema()
                with self._auth._connect() as conn, conn.cursor() as cur:
                    cur.execute(_INSERT, params)
        except Exception:
            raise AuditUnavailable() from None

    def _page(
        self, cursor, actor: TenantContext, filters: AuditFilters, now: datetime,
    ) -> list[AuditEvent]:
        start, end = filters.bounds(now)
        exact = {
            "tenant_id": actor.tenant_id, "actor": filters.user_id,
            "event_type": filters.event_type, "decision": filters.decision,
        }
        if cursor is None:
            rows = [
                row for row in self._auth._audit_logs
                if row.occurred_at <= end and (start is None or row.occurred_at >= start)
                and all(v is None or getattr(row, k) == v for k, v in exact.items())
            ]
            rows.sort(key=lambda r: (r.occurred_at, r.event_id), reverse=True)
            return rows[filters.offset:filters.offset + filters.limit]
        clauses = ["occurred_at <= %s"]
        params = [end]
        if start is not None:
            clauses.append("occurred_at >= %s")
            params.append(start)
        for key, value in exact.items():
            if value is not None:
                clauses.append(f"{key} = %s")
                params.append(value)
        cursor.execute(
            f"SELECT {_NAMES} FROM bay_audit_logs WHERE " + " AND ".join(clauses)
            + " ORDER BY occurred_at DESC, event_id DESC LIMIT %s OFFSET %s",
            (*params, filters.limit, filters.offset),
        )
        return [
            AuditEvent.model_validate(dict(zip(_COLUMNS, row, strict=True)))
            for row in cursor.fetchall()
        ]
