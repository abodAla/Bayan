"""Internal scope consumers, independent of the legacy demo graph.

The central authorization service must construct a fresh AuthorizationContext,
validate active memberships, sources and grants, and revalidate before delivery.
These helpers neither mint permissions nor authorize cloud processing.
"""

import re
from dataclasses import dataclass, replace

from app.agents.contracts import AuthorizationContext, ViewGrant
from app.agents.execution_plan import ExecutionPlan
from app.agents.sql_catalog import CatalogEntry
from app.services.ingestion.exceptions import TenantIsolationError, TenantScopeError
from app.services.ingestion.models import SearchHit
from app.services.ingestion.pgvector_index import PgVectorDocumentIndex
from app.services.ingestion.tenant_scope import TenantScope, validate_tenant_id
from app.services.onboarding.catalog.builder import semantic_entry_to_catalog_entry
from app.services.onboarding.governance.identity import (
    AuthorizationError,
    TenantPermissionAuthorizer,
)
from app.services.onboarding.indexing.repository import SemanticIndexRepository

# Proposed names from ADR-009; reconcile centrally with Waleed before activation.
CHAT_USE = "chat.use"
SQL_QUERY = "sql.query"
RAG_SEARCH = "rag.search"
ANALYTICS_USE = "analytics.use"
REPORT_GENERATE = "reports.generate"
REPORT_EXPORT = "reports.export"
DOCUMENT_READ = "documents.read"

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
MAX_GRANTS = 1000


def _deny() -> AuthorizationError:
    # Never expose the existence, identity or classification of a denied resource.
    return AuthorizationError("resource_scope_denied", "لا تتوفر موارد مخولة لهذا الطلب.")


def require_scope(context: AuthorizationContext, *permissions: str) -> None:
    if not isinstance(context, AuthorizationContext):
        raise _deny()
    principal = context.principal
    try:
        canonical = validate_tenant_id(principal.tenant_id)
    except TenantScopeError:
        raise _deny() from None
    if canonical != principal.tenant_id:
        raise _deny()
    authorizer = TenantPermissionAuthorizer()
    for permission in permissions:
        authorizer.require(principal, principal.tenant_id, permission)


def require_plan_permissions(
    context: AuthorizationContext, plan: ExecutionPlan, *, wants_report: bool = False,
) -> None:
    """Authorize a fixed plan before invoking any specialist or generating a report.

    Export is a separate operation after server-owned persistence/revalidation.
    Requesting a file is not a grant. Hybrid report intent must be supplied
    explicitly when it is not encoded by plan.intent.
    """
    require_scope(context, CHAT_USE)
    if "sql_agent" in plan.steps:
        require_scope(context, SQL_QUERY)
        if not context.views:
            raise _deny()
    if "rag_agent" in plan.steps:
        require_scope(context, RAG_SEARCH, DOCUMENT_READ)
        if not context.document_ids:
            raise _deny()
    if "analyst_agent" in plan.steps:
        require_scope(context, ANALYTICS_USE)
    if wants_report or plan.intent == "report" or plan.output_format != "chat":
        require_scope(context, REPORT_GENERATE)
    if plan.output_format != "chat":
        require_scope(context, REPORT_EXPORT)


def safe_identifier(value: str) -> bool:
    """First scoped SQL release uses simple unquoted PostgreSQL identifiers."""
    return bool(_IDENTIFIER.fullmatch(value))


@dataclass(frozen=True, slots=True)
class ScopedView:
    grant: ViewGrant
    catalog: CatalogEntry  # qualified name, only this request's allowed columns

    @property
    def qualified_name(self) -> str:
        return f"{self.grant.schema_name}.{self.grant.view_name}"


@dataclass(frozen=True, slots=True)
class ScopedCatalog:
    source_id: str
    views: tuple[ScopedView, ...]

    def prompt_entries(self) -> list[CatalogEntry]:
        return [view.catalog for view in self.views]


def resolve_scoped_catalog(
    context: AuthorizationContext, repository: SemanticIndexRepository, *,
    source_id: str | None = None,
) -> ScopedCatalog:
    """Exact ID/tenant/source/schema/classification intersection, no demo fallback.

    A server-selected source is required if grants span multiple sources.
    Stale/missing grants cause a generic rejection, not partial widening.
    """
    require_scope(context, CHAT_USE, SQL_QUERY)
    if not context.views or len(context.views) > MAX_GRANTS:
        raise _deny()
    sources = {grant.source_id for grant in context.views}
    if source_id is None:
        if len(sources) != 1:
            raise _deny()
        source_id = next(iter(sources))
    if source_id not in sources:
        raise _deny()
    grants = tuple(grant for grant in context.views if grant.source_id == source_id)
    by_id = {grant.entry_id: grant for grant in grants}
    names = {(grant.schema_name, grant.view_name) for grant in grants}
    if len(names) != len(grants):
        raise _deny()
    if any(
        not safe_identifier(grant.schema_name) or not safe_identifier(grant.view_name)
        or grant.schema_name.startswith("pg_") or grant.schema_name == "information_schema"
        for grant in grants
    ):
        raise _deny()
    try:
        entries = repository.list_active_views(
            tenant_id=context.principal.tenant_id, source_id=source_id,
            allowed_views=sorted({grant.view_name for grant in grants}),
            allowed_classifications=sorted({grant.classification for grant in grants}),
            allowed_entry_ids=sorted(by_id),
        )
    except Exception:
        # Do not attach connection diagnostics to public authorization errors.
        raise _deny() from None

    resolved: dict[str, ScopedView] = {}
    for entry in entries:
        grant = by_id.get(entry.entry_id)
        if (
            grant is None or entry.entry_id in resolved
            or entry.tenant_id != context.principal.tenant_id
            or entry.source_id != source_id
            or entry.schema_name != grant.schema_name
            or entry.technical_name != grant.view_name
            or entry.schema_qualified_name != f"{grant.schema_name}.{grant.view_name}"
            or entry.classification != grant.classification
            or entry.entry_type != "view" or entry.indexing_state != "indexed"
        ):
            raise _deny()
        try:
            catalog = semantic_entry_to_catalog_entry(entry)
        except (ValueError, TypeError, AttributeError) as exc:
            raise _deny() from exc
        if not all(safe_identifier(column.name) for column in catalog.columns):
            raise _deny()
        raw_columns = entry.metadata_payload.get("columns") or []
        if len(raw_columns) != len(catalog.columns):
            # The legacy builder may deduplicate invalid column metadata; the
            # scoped path rejects it rather than silently changing the schema.
            raise _deny()
        resolved[entry.entry_id] = ScopedView(
            grant, replace(catalog, view=entry.schema_qualified_name),
        )
    if set(resolved) != set(by_id):
        raise _deny()
    return ScopedCatalog(source_id, tuple(
        sorted(resolved.values(), key=lambda view: view.qualified_name)
    ))


def search_scoped_documents(
    context: AuthorizationContext, index: PgVectorDocumentIndex,
    query_vector: list[float], *, top_k: int = 5,
) -> list[SearchHit]:
    """Search only explicitly granted document IDs, before top-k in pgvector.

    The supplied embedding must itself be produced under an approved processing
    policy. This helper never calls a model, a global index or a fallback.
    """
    require_scope(context, CHAT_USE, RAG_SEARCH, DOCUMENT_READ)
    if not context.document_ids:
        return []
    if len(context.document_ids) > MAX_GRANTS:
        raise _deny()
    scope = TenantScope(
        context.principal.tenant_id, context.document_security_levels,
    )
    hits = index.search(
        scope, query_vector, top_k=top_k, allowed_document_ids=context.document_ids,
    )
    for hit in hits:
        payload = hit.payload
        if (
            payload.get("tenant_id") != context.principal.tenant_id
            or payload.get("document_id") not in context.document_ids
            or payload.get("security_level") not in context.document_security_levels
            or payload.get("document_status") != "indexed"
            or payload.get("indexing_status") != "ready"
        ):
            raise TenantIsolationError("Document result outside explicit scope")
    return hits
