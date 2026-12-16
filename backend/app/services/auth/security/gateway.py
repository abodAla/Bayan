"""One server-selected source and one checked, masked result per SQL operation."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from time import perf_counter
from uuid import UUID, uuid4

import psycopg

from app.agents.sql_catalog import get_catalog
from app.core.config import get_settings
from app.services.auth.resource_scope import ResourceAuthorization
from app.services.auth.roles import resolve_allowed_views
from app.services.auth.tenant_scope import TenantContext, _valid_identifier
from app.services.onboarding.governance.identity import Principal
from app.services.onboarding.indexing import PgVectorSemanticRepository, SemanticIndexRepository

from .catalog_guard import GuardedView, guarded_catalog
from .classification import classify_field
from .grants import RestrictedGrantStore
from .masking import DataMaskingEngine, OutputField, denied, redact_text
from .policy import SecurityPolicyEngine
from .sql_projection import Projection, plan_projection

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuerySource:
    """Returned only by the trusted tenant connector, never by graph state or HTTP."""

    tenant_id: str
    source_id: str
    repository: SemanticIndexRepository | None = field(repr=False)
    connect: Callable[[], psycopg.Connection] = field(repr=False)


def configured_source(context: TenantContext) -> QuerySource:
    """Single-tenant deployment. Multi-tenant applications supply their own resolver."""
    cfg = get_settings()
    if cfg.catalog_source == "static_v1" and context.tenant_id == cfg.catalog_tenant_id:
        return QuerySource(
            context.tenant_id, "static_v1", None,
            partial(psycopg.connect, cfg.odoo_database_url, connect_timeout=3),
        )
    tenant = os.getenv("BAYAN_QUERY_TENANT_ID")
    source_id = os.getenv("BAYAN_QUERY_SOURCE_ID")
    reader = os.getenv("BAYAN_QUERY_READER_DSN")
    if (
        cfg.catalog_source not in {"auto", "semantic_v2"} or tenant != context.tenant_id
        or not _valid_identifier(source_id) or not reader or reader == cfg.database_url
    ):
        raise denied()
    return QuerySource(
        tenant, source_id, PgVectorSemanticRepository(),
        partial(psycopg.connect, reader, connect_timeout=3),
    )


def _demo(context: TenantContext, source: QuerySource) -> tuple[GuardedView, ...]:
    cfg = get_settings()
    if (
        source.source_id != "static_v1" or cfg.catalog_source != "static_v1"
        or context.tenant_id != cfg.catalog_tenant_id
    ):
        raise denied()
    allowed = resolve_allowed_views(context.roles, context.allowed_views)
    return tuple(
        GuardedView(
            "public." + entry.view, entry,
            tuple(OutputField(c.name, classify_field({"name": c.name}).kind)
                  for c in entry.columns),
            False, "static_v1",
        )
        for entry in get_catalog(allowed, tenant_id=context.tenant_id)
        if entry.source == "static_v1"
    )


@dataclass(frozen=True)
class ReleasedQuery:
    rows: list[dict] = field(repr=False)
    truncated: bool
    preview: str


def _read(source: QuerySource, plan: Projection) -> ReleasedQuery:
    with source.connect() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '5s'")
        cur.execute("SET LOCAL search_path = pg_catalog")
        for relation in plan.relations:
            cur.execute(
                """
                SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                """, tuple(relation.split(".")),
            )
            if cur.fetchone() not in (("v",), ("m",)):
                raise denied()
        cur.execute(plan.statement)
        names = tuple(column.name for column in cur.description)
        rows = cur.fetchmany(plan.max_rows + 1)
        safe = DataMaskingEngine.release(plan.fields, names, rows[:plan.max_rows])
        return ReleasedQuery(safe, len(rows) > plan.max_rows, plan.preview)


class ProjectionRejected(ValueError):
    """Only a rejected SQL proposal can trigger regeneration."""


class QueryGateway:
    def __init__(
        self, principal: Principal, grants: RestrictedGrantStore,
        resolver: Callable[[TenantContext], QuerySource] = configured_source,
        *, request_id: UUID | None = None,
    ):
        self.context = ResourceAuthorization().require_chat(principal)
        self._request_id = request_id or uuid4()
        self._grants = grants
        self._resolver = resolver
        self._prompt_scope = None

    def _snapshot(self) -> tuple[QuerySource, tuple[GuardedView, ...]]:
        source = self._resolver(self.context)
        if not isinstance(source, QuerySource) or not _valid_identifier(source.source_id):
            raise denied()
        self.context.require_tenant(source.tenant_id)
        access = self._grants.load(self.context, source_id=source.source_id)
        if source.repository is None:
            views = _demo(self.context, source)
        else:
            views = guarded_catalog(
                self.context, source_id=source.source_id, repository=source.repository,
                engine=SecurityPolicyEngine(access=access), masking=True,
            )
        if not views:
            raise denied()
        return source, views

    def prompt(self, question: str, max_rows: int) -> list[dict[str, str]]:
        started = perf_counter()
        try:
            source, views = self._snapshot()
            self._prompt_scope = (source.source_id, views)
            schema = "\n".join(
                v.qualified + " (" + ", ".join(
                    f"{c.name} {c.type}" for c in v.catalog.columns
                ) + ")" for v in views
            )
            if redact_text(schema) != schema:
                raise denied()
            return [
                {"role": "system", "content": (
                    "اكتب استعلام PostgreSQL SELECT واحدًا فقط من المشاهد المحددة. "
                    "استخدم أسماء الأعمدة صراحة. يُسمح بـ WITH غير التكرارية وUNION ALL. "
                    "استخدم UNION للأعمدة العامة فقط. تجنب الاستعلامات المتداخلة. "
                    f"حد الصفوف {max_rows}. لا تضف شرحًا.\n{schema}"
                )},
                {"role": "user", "content": redact_text(question)},
            ]
        except Exception:
            self._record("denied", started)
            raise denied() from None

    def _record(self, decision: str, started: float, count: int = 0, plan=None) -> None:
        self._grants.audit.record(
            self.context, "sql.query", decision, request_id=self._request_id,
            plan=plan, rows_count=count, started=started,
        )
        # The application logger receives only server IDs and counters.
        _log.info(
            "sql_access tenant=%s actor=%s decision=%s rows=%d",
            self.context.tenant_id, self.context.user_id, decision, count,
        )

    def execute(self, sql: str, max_rows: int) -> ReleasedQuery:
        started = perf_counter()
        try:
            source, views = self._snapshot()
            if self._prompt_scope is not None and self._prompt_scope != (source.source_id, views):
                raise denied()
            try:
                plan = plan_projection(sql, views, max_rows)
            except PermissionError:
                raise ProjectionRejected("Unsupported projection") from None
            result = _read(source, plan)
            # Recheck even after a successful read. Never release results on a stale
            # session, revocation, source switch or a changed authorization snapshot.
            current, latest = self._snapshot()
            if source.source_id != current.source_id or views != latest:
                raise denied()
        except ProjectionRejected:
            self._record("rejected", started)
            raise
        except Exception:
            self._record("denied", started)
            raise denied() from None
        self._record("allowed", started, len(result.rows), plan)
        return result
