"""Server-side checks and scoped republication of an approved institutional catalog."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter

from psycopg import sql

from app.services.auth.authorization import AuthorizationEngine
from app.services.auth.member_repository import TenantMemberRepository
from app.services.auth.roles import ORG_ADMIN_ROLES, PERMISSION_SETTINGS_MANAGE
from app.services.auth.tenant_scope import TenantContext, _valid_identifier
from app.services.onboarding.connectors import build_discovery_report_from_catalog
from app.services.onboarding.governance.identity import Principal
from app.services.onboarding.indexing import SemanticIndexer
from app.services.onboarding.workflow.bridge import build_approved_semantics_map

from .catalog_guard import guarded_catalog
from .gateway import QuerySource, configured_source
from .grants import RestrictedGrantStore
from .masking import denied
from .models import ResourcePolicy, SecurityTier
from .policy import SecurityPolicyEngine


@dataclass(frozen=True)
class IndexReview:
    total: int
    rebuild: int
    retire: int
    applied: bool


def _approved_report(organization, source_id):
    """Require explicit source mapping, lineage and reviewed classifications."""
    if organization.get("status") != "active" or any(
        change.get("status") in {"pending", "escalated", "approved"}
        for change in organization.get("schema_changes", [])
    ):
        raise denied()
    sources = [s for s in organization["data_sources"] if s["id"] == source_id]
    catalog = organization["physical_catalog"]
    if len(sources) != 1 or any(not row.get("source_id") for row in catalog):
        raise denied()
    if sources[0].get("read_only") is not True or sources[0].get("enabled", True) is not True:
        raise denied()
    objects = [row for row in catalog if row["source_id"] == source_id]
    if not objects or any(
        not row.get("columns") or not row.get("object_ref")
        or row.get("object_type") not in {"table", "view"}
        or (row["object_type"] == "view" and not isinstance(row.get("dependencies"), list))
        for row in objects
    ):
        raise denied()
    semantics = build_approved_semantics_map({**organization, "physical_catalog": objects})
    report = build_discovery_report_from_catalog(source=sources[0], catalog_tables=objects)
    names = {obj.schema_qualified_name for obj in report.objects}
    if names != set(semantics) or len(names) != len(objects):
        raise denied()
    for spec in semantics.values():
        SecurityTier.parse(spec.get("classification"))
    return report, semantics


def _probe_reader(source, views):
    """Check the active role and projected column names without fetching business rows."""
    with source.connect() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '5s'")
        cur.execute("SET LOCAL search_path = pg_catalog")
        for view in views:
            schema, name = view.qualified.split(".")
            cur.execute(
                """
                SELECT c.relkind IN ('v','m') AND NOT r.rolsuper AND NOT r.rolbypassrls
                  AND has_table_privilege(c.oid, 'SELECT')
                  AND NOT has_table_privilege(c.oid, 'INSERT,UPDATE,DELETE,TRUNCATE')
                  AND NOT has_any_column_privilege(c.oid, 'UPDATE,INSERT')
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_roles r ON r.rolname = current_user
                WHERE n.nspname = %s AND c.relname = %s
                """, (schema, name),
            )
            if cur.fetchone() != (True,):
                raise denied()
            names = tuple(f.name for f in view.fields)
            cur.execute(sql.SQL("SELECT {} FROM {} LIMIT 0").format(
                sql.SQL(", ").join(map(sql.Identifier, names)), sql.Identifier(schema, name),
            ))
            if tuple(col.name for col in cur.description) != names:
                raise denied()


class SourceMaintenance:
    """Use only with the server's workflow store and connector. No HTTP-supplied DSN."""

    def __init__(self, auth, resolver: Callable[[TenantContext], QuerySource] = configured_source):
        self._members = TenantMemberRepository(auth)
        self._grants = RestrictedGrantStore(auth)
        self._resolver = resolver

    def _source(self, actor: TenantContext):
        if len(actor.roles) != 1 or not actor.roles.issubset(ORG_ADMIN_ROLES):
            raise denied()
        with self._members._transaction(actor, permission=PERMISSION_SETTINGS_MANAGE):
            pass
        source = self._resolver(actor)
        if (
            not isinstance(source, QuerySource) or source.tenant_id != actor.tenant_id
            or not _valid_identifier(source.source_id) or source.source_id == "static_v1"
            or source.repository is None
        ):
            raise denied()
        return source

    def check(self, principal: Principal) -> int:
        """Return the number of usable views in this manager's approved scope."""
        actor = AuthorizationEngine().require_identity(principal)
        started = perf_counter()
        try:
            source = self._source(actor)
            grants = self._grants.load(actor, source_id=source.source_id)
            views = guarded_catalog(
                actor, source_id=source.source_id, repository=source.repository,
                engine=SecurityPolicyEngine(access=grants), masking=True,
            )
            if not views:
                raise denied()
            _probe_reader(source, views)
        except Exception:
            self._grants.audit.record(actor, "source.check", "denied", started=started)
            raise denied() from None
        self._grants.audit.record(
            actor, "source.check", "allowed", started=started, rows_count=len(views),
        )
        return len(views)

    def reindex(
        self, principal: Principal, workflow, *, organization_id: str | None = None,
        apply: bool = False, embedder=None,
    ) -> IndexReview:
        """Preview by default. Apply only to this tenant and its configured source."""
        actor = AuthorizationEngine().require_identity(principal)
        started = perf_counter()
        event = "catalog.reindex" if apply is True else "catalog.preview"
        try:
            source = self._source(actor)
            key = actor.tenant_id if organization_id is None else organization_id
            if not _valid_identifier(key):
                raise denied()
            org = workflow.get_organization(key)
            if org["id"] != key:
                raise denied()
            actor.require_tenant(org.get("tenant_id", org["id"]))
            report, semantics = _approved_report(org, source.source_id)
            scope = {"tenant_id": actor.tenant_id, "source_id": source.source_id}
            indexer = SemanticIndexer(repository=source.repository, embedder=embedder)
            entries = indexer.builder.build_from_report(
                report, **scope, embedding_config_id=indexer.embedder.config_id,
                approved_semantics=semantics,
            )
            if not any(entry.entry_type == "view" for entry in entries):
                raise denied()
            for entry in entries:
                if entry.entry_type in ("view", "table"):
                    ResourcePolicy.from_entry(entry)
            existing = source.repository.fetch_existing_states(**scope)
            active = {k: v for k, v in existing.items() if v.indexing_state == "indexed"}
            expected = {e.entry_id: (e.content_hash, e.embedding_config_id) for e in entries}
            rebuild = sum(
                key not in active or (active[key].content_hash, active[key].embedding_config_id)
                != signature for key, signature in expected.items()
            )
            review = IndexReview(len(entries), rebuild, len(active.keys() - expected), False)
            if apply is True:
                with self._members._transaction(actor, permission=PERMISSION_SETTINGS_MANAGE):
                    pass
                summary = indexer.index_report(report, **scope, approved_semantics=semantics)
                after = source.repository.fetch_existing_states(**scope)
                if {
                    key: (state.content_hash, state.embedding_config_id)
                    for key, state in after.items() if state.indexing_state == "indexed"
                } != expected:
                    raise denied()
                review = IndexReview(
                    summary.total_active, summary.embedded_count, summary.retired, True,
                )
        except Exception as exc:
            decision = "denied" if isinstance(exc, PermissionError) else "failed"
            self._grants.audit.record(actor, event, decision, started=started)
            raise denied() from None
        self._grants.audit.record(
            actor, event, "allowed", started=started, rows_count=review.total,
        )
        return review
