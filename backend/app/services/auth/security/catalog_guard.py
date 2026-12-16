"""Build a queryable subset from one source's active relations and lineage."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter

from app.agents.sql_catalog import CatalogEntry
from app.services.auth.tenant_scope import TenantContext
from app.services.onboarding.catalog import semantic_entry_to_catalog_entry
from app.services.onboarding.governance.identity import AuthorizationError
from app.services.onboarding.indexing.models import SemanticEntry
from app.services.onboarding.indexing.repository import (
    InMemorySemanticRepository,
    PgVectorSemanticRepository,
    SemanticIndexRepository,
)

from .classification import FieldKind, classify_entry_fields
from .masking import OutputField
from .models import ResourcePolicy, SecurityTier
from .policy import SecurityPolicyEngine


def _relations(
    repository: SemanticIndexRepository, tenant_id: str, source_id: str,
) -> list[SemanticEntry]:
    """Read policy inputs only. list_active_views omits tables and Blacklist collisions."""
    if isinstance(repository, PgVectorSemanticRepository):
        from psycopg.rows import class_row

        # A single statement gives the policy and dependency graph the same snapshot.
        with (
            repository._connect() as conn,
            conn.cursor(row_factory=class_row(SemanticEntry)) as cur,
        ):
            cur.execute(
                """
                SELECT entry_id, tenant_id, source_id, schema_name, schema_qualified_name,
                       object_ref, entry_type, technical_name, classification, indexing_state,
                       metadata_fingerprint, content_hash, embedding_config_id, catalog_version,
                       rules_version, '' AS label_ar, '' AS description_ar,
                       '' AS description_source, '' AS searchable_text,
                       '{}'::text[] AS concepts, '{}'::text[] AS synonyms,
                       CASE WHEN lower(classification) = 'blacklist' THEN '{}'::jsonb
                            ELSE metadata_payload END AS metadata_payload
                FROM onboarding_semantic_entries
                WHERE tenant_id = %s AND source_id = %s AND indexing_state = 'indexed'
                    AND entry_type IN ('table', 'view')
                """,
                (tenant_id, source_id),
            )
            return cur.fetchall()
    if isinstance(repository, InMemorySemanticRepository):
        # apply_changes atomically replaces the record dictionary.
        return [
            record.entry for record in repository._records.values()
            if record.entry.tenant_id == tenant_id and record.entry.source_id == source_id
            and record.entry.indexing_state == "indexed"
            and record.entry.entry_type in ("table", "view")
        ]
    # A filtered list cannot establish uniqueness, even for a view with no dependencies.
    raise AuthorizationError("catalog_unavailable", "تعذر التحقق من كتالوج المؤسسة.")


def _project(entry: SemanticEntry) -> CatalogEntry:
    """Keep identifiers and normalized types. Free text and samples can name denied objects."""
    columns = [
        {"name": column["name"], "data_type": column.get("data_type", "")}
        for column in entry.metadata_payload["columns"]
    ]
    safe = replace(
        entry, label_ar="", description_ar="", concepts=(), synonyms=(),
        metadata_payload={"columns": columns},
    )
    return semantic_entry_to_catalog_entry(safe)


@dataclass(frozen=True)
class GuardedView:
    qualified: str
    catalog: CatalogEntry
    fields: tuple[OutputField, ...]
    restricted: bool
    fingerprint: str


def _output_fields(row: SemanticEntry, tier: SecurityTier) -> tuple[OutputField, ...]:
    fields = []
    for field, column in zip(
        classify_entry_fields(row), row.metadata_payload["columns"], strict=True,
    ):
        level = SecurityTier.parse(column.get("classification", "public"))
        if (
            not field.column.isidentifier() or field.kind is FieldKind.SECRET
            or level in (SecurityTier.BLACKLIST, SecurityTier.RESTRICTED)
        ):
            raise ValueError("Invalid field policy")
        kind = field.kind
        if SecurityTier.MASKED in (tier, level) and kind is FieldKind.UNCLASSIFIED:
            kind = FieldKind.SENSITIVE
        fields.append(OutputField(field.column, kind))
    return tuple(fields)


def guarded_catalog(
    context: TenantContext, *, source_id: str, repository: SemanticIndexRepository,
    engine: SecurityPolicyEngine, masking: bool,
) -> tuple[GuardedView, ...]:
    rows = _relations(repository, context.tenant_id, source_id)
    if any(
        row.tenant_id != context.tenant_id or row.source_id != source_id
        or row.indexing_state != "indexed" or row.entry_type not in ("view", "table")
        for row in rows
    ):
        raise AuthorizationError("catalog_scope_invalid", "نطاق الكتالوج غير صالح.")

    # Count before filtering by tier so a denied twin cannot be hidden by a public one.
    names = Counter(row.technical_name.casefold() for row in rows if row.entry_type == "view")
    qualified = Counter(row.schema_qualified_name.casefold() for row in rows)
    candidates: dict[str, tuple[SemanticEntry, ResourcePolicy]] = {}
    fields: dict[str, tuple[OutputField, ...]] = {}
    graph = TopologicalSorter()
    for row in rows:
        try:
            policy = ResourcePolicy.from_entry(row)
        except (TypeError, ValueError):
            continue
        name = policy.qualified_name
        if policy.dependencies is None or qualified[name.casefold()] != 1:
            continue
        if policy.resource_type == "table":
            # Public base tables can substantiate a dependency but never enter the catalog.
            if policy.tier is not SecurityTier.PUBLIC:
                continue
        else:
            if names[policy.resource_name.casefold()] != 1:
                continue
            decision = engine._evaluate_direct(
                context.principal, source_id=source_id, policy=policy,
            )
            if not (decision.allows_raw or (masking and decision.requires_masking)):
                continue
        try:
            fields[name] = _output_fields(row, policy.tier)
        except (TypeError, ValueError):
            continue
        candidates[name] = (row, policy)
        graph.add(name, *policy.dependencies)

    # Missing nodes, cycles and their descendants cannot establish authorization.
    try:
        graph.prepare()
    except CycleError:
        pass  # Independent acyclic components can still be processed.
    approved: set[str] = set()
    restricted: set[str] = set()
    protected: set[str] = set()
    while graph.is_active():
        ready = graph.get_ready()
        for name in ready:
            if name not in candidates:
                continue
            _, policy = candidates[name]
            if not approved.issuperset(policy.dependencies):
                continue
            # Discovery reports relation dependencies, not column lineage. A renamed
            # upstream protected value therefore taints the entire downstream output.
            if not protected.isdisjoint(policy.dependencies):
                fields[name] = tuple(OutputField(f.name, FieldKind.SENSITIVE) for f in fields[name])
            if any(f.kind is not FieldKind.UNCLASSIFIED for f in fields[name]):
                if not masking and policy.resource_type == "view":
                    continue
                protected.add(name)
            approved.add(name)
            if policy.tier is SecurityTier.RESTRICTED or not restricted.isdisjoint(
                policy.dependencies
            ):
                restricted.add(name)
        graph.done(*ready)

    chosen = sorted(
        (row for name, (row, _) in candidates.items()
         if name in approved and row.entry_type == "view"),
        key=lambda row: row.technical_name,
    )
    return tuple(
        GuardedView(
            row.schema_qualified_name, _project(row), fields[row.schema_qualified_name],
            row.schema_qualified_name in restricted, row.metadata_fingerprint,
        )
        for row in chosen
    )


def authorized_catalog(
    context: TenantContext, *, source_id: str, repository: SemanticIndexRepository,
    engine: SecurityPolicyEngine,
) -> tuple[tuple[CatalogEntry, ...], tuple[str, ...], tuple[str, ...]]:
    """Legacy raw consumers never see views requiring masking."""
    views = guarded_catalog(
        context, source_id=source_id, repository=repository, engine=engine, masking=False,
    )
    return (
        tuple(view.catalog for view in views),
        tuple(view.qualified for view in views),
        tuple(view.qualified for view in views if view.restricted),
    )
