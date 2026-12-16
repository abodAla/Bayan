# AK-03.01–12 — security policy and authorized catalogs (FR-29)

Use an authenticated Principal and a source selected by the server for that
tenant. Rebuild the scope on every request. Never deserialize approvals,
policies, or identities from a client or a model.

```python
from app.services.auth.resource_scope import resolve_query_scope
from app.services.auth.security import RestrictedGrantStore

grants = RestrictedGrantStore(auth_repository)
scope = resolve_query_scope(
    principal, source_id=source_id, repository=semantic_repository, grant_store=grants,
)
# Stop on an empty catalog. Use scope.catalog directly for authorized metadata.
# After resolving every relation in the SQL AST against the same source:
scope.require_views(resolved_schema_qualified_names)
```

| Tier | Eligibility for the raw query scope |
| --- | --- |
| Public | Requires chat permission, role/view entitlement and valid lineage. |
| Masked | Excluded from raw access. Use QueryGateway for masked release. |
| Restricted | Additionally requires an exact, current approval, including for owners. |
| Blacklist | Always excluded, including through dependencies and aliases. |

The in-memory and pgvector readers inspect active views and tables from one
tenant/source snapshot. Scope resolution rejects providers that only expose
`list_active_views`. A filtered listing can hide a blocked view with the
same name in another schema. A missing dependency, ambiguous view name, cycle,
invalid identity or unknown classification excludes the affected paths.
Public tables can establish lineage but never become query targets. Views
must declare dependencies explicitly. Only an empty array establishes that
a view has no dependencies. Reindex legacy entries missing this metadata
before granting Restricted access or authorizing a query. Only catalog
resolution can authorize a view with dependencies.

The catalog contains technical identifiers and normalized types. Free text,
samples and synonyms are excluded. Field discovery checks names, labels,
types, key flags and categorical patterns. Secrets block the relation.
Views with sensitive fields require the masked gateway.
A REVIEW finding relies on the declared resource tier and warrants human
review. The classifier cannot prove the absence of personal data.

## Restricted approvals

Use `grants.grant(manager, user_id=..., entry=...)` with the authoritative
active Restricted entry. Use `grants.revoke(manager, user_id=..., policy=...)`
with its exact ResourcePolicy, even after retirement. These are server-side
methods. They share the live member management checks, self-edit protection,
and tenant write lock. Repeated writes are idempotent.

The auth schema creates `bay_restricted_view_grants` with a composite membership
foreign key. An approval matches tenant, user, membership, source, schema,
view and structural fingerprint. Changed roles, allowed views or member
activation clear the membership's approvals along with session invalidation.
Omitting the store excludes Restricted. Storage errors abort scope resolution.
`scope.restricted_views` also flags authorized descendants of Restricted views.

## Masked execution and publication

The serving path is REST or SSE → `AgentAccess` → SQL agent → `QueryGateway`.
A private Python context carries the authenticated principal, live grant store
and connector during graph execution. Each SSE step enters the same private
context. Neither the connection nor credentials enter graph state. An
unbound SQL node returns a refusal. Only sanitized rows reach summaries,
the analyst, the reporter and the response table.

The gateway obtains the approved catalog before prompting, before the read
and before release. Each snapshot reloads session and grant state. A source
change, changed catalog, missing approval or revoked session stops delivery.
Use one gateway per request. The catalog in a prompt contains identifiers
and normalized types only. The server renders PostgreSQL from a checked
SQLGlot tree with explicit schemas, an enforced row bound and a read-only
transaction. Use a dedicated least-privilege reader with access only to
approved views. Access logs contain server IDs, decision and row count.
The response and chat history contain a SQL preview with literals replaced.
No raw database errors or rejected proposals are sent to the repair model.

The agent accepts one SELECT with direct views, aliases, explicitly resolved
column references, joins on public keys, filters and supported aggregates.
Single-view stars expand against the snapshot. Ambiguous names, duplicate
outputs, unrecognized expressions, protected predicates and sort keys,
recursive or nested WITH clauses and inline subqueries are rejected.
A top-level WITH may define up to eight ordered, nonrecursive CTEs. Each
one sees only approved physical views and earlier definitions. The whole
statement may contain up to sixteen SELECTs. UNION ALL combines sensitivity
by ordinal, suppressing mixed columns completely. UNION with duplicate
elimination requires public outputs to avoid leaking protected equality.
ORDER BY on a union may name public output columns only. Only the outer
result receives the automatic row cap. The standalone historical
AST validator and demo reader are compatibility helpers, outside this path.

Direct sensitive columns retain their source rule through aliases. Derived
sensitive values and fields with no more specific rule on Masked views
are fully suppressed. With only relation-level lineage, descendants of a
protected relation are masked conservatively. Restricted still requires an
exact approval. Blacklist and secrets remain excluded. Cursor order, names
and row width must match the release plan. Nested result payloads cannot
pass as public scalar values.

The semantic builder removes protected samples before embedding or hashing.
It retains a limited set of public categorical hints, including city and
program name. Blocked relations, their known dependants and corresponding
relationships are excluded. Reindex existing sources after deployment.
Review historical metadata, retired rows, cached vectors and logs separately.
This change does not delete stored data. Pattern filtering for unstructured
text is best effort. Names without labels and unreported schema changes
still require review. Only public documents should enter the RAG path.

## Configure the source

- Demo only: set `CATALOG_SOURCE=static_v1` and explicitly match
  `CATALOG_TENANT_ID` to the demo institution. This uses the configured
  demo reader. No other tenant inherits it.
- For one institution with a pgvector catalog use `auto` or `semantic_v2`
  with server environment variables `BAYAN_QUERY_TENANT_ID`,
  `BAYAN_QUERY_SOURCE_ID` and `BAYAN_QUERY_READER_DSN`. Supply the reader
  through the deployment secret store. The platform database stays separate.
- For multiple institutions the integration lead supplies a server resolver
  via `app.state.bayan_query_source`. It accepts a verified `TenantContext`
  and returns `QuerySource(tenant_id, source_id, repository, connect)` from
  the active connector registry. Return a fresh PostgreSQL connection from
  `connect()`. Bind both catalog and reader to the same source. Raise on
  any missing, disabled or ambiguous mapping. Never accept a client DSN.
  The built-in resolver never falls back to the demo from semantic mode.

Test with `python -m pytest tests/test_rbac_security_tiers.py` from backend
using a disposable pgvector database. The live test creates an isolated
view and checks projection, truncation, schema binding and revocation.
