"""Grant-aware preparation tests. Never open a real institutional source."""

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents.contracts import AuthorizationContext, ViewGrant
from app.agents.execution_plan import ExecutionPlan
from app.agents.scoped_resources import (
    ANALYTICS_USE,
    CHAT_USE,
    DOCUMENT_READ,
    RAG_SEARCH,
    REPORT_EXPORT,
    REPORT_GENERATE,
    SQL_QUERY,
    require_plan_permissions,
    resolve_scoped_catalog,
    search_scoped_documents,
)
from app.agents.scoped_sql import describe_scoped_rows, validate_scoped_select
from app.services.ingestion.exceptions import TenantIsolationError
from app.services.ingestion.models import SearchHit
from app.services.onboarding.governance.identity import AuthorizationError, Principal
from app.services.onboarding.indexing.models import IndexedRecord, SemanticEntry
from app.services.onboarding.indexing.repository import InMemorySemanticRepository

PERMISSIONS = frozenset({
    CHAT_USE, SQL_QUERY, RAG_SEARCH, DOCUMENT_READ, ANALYTICS_USE,
    REPORT_GENERATE, REPORT_EXPORT,
})
GRANT = ViewGrant("granted-id", "source-a", "approved", "v_sales", "masked")


def context(views=(GRANT,), docs=frozenset({"doc-a"}), permissions=PERMISSIONS):
    return AuthorizationContext(
        Principal("user", "tenant-a", frozenset({"employee"}), permissions, "m", "s"),
        views, docs, frozenset({"عام"}) if docs else frozenset(),
    )


def entry(**updates):
    base = SemanticEntry(
        entry_id=GRANT.entry_id, tenant_id="tenant-a", source_id=GRANT.source_id,
        schema_name=GRANT.schema_name, schema_qualified_name="approved.v_sales",
        object_ref="view:approved.v_sales", entry_type="view", technical_name=GRANT.view_name,
        label_ar="المبيعات", description_ar="مبيعات معتمدة", description_source="reviewed",
        classification=GRANT.classification, concepts=("مبيعات",), synonyms=(),
        searchable_text="مبيعات", metadata_payload={"columns": [
            {"name": "amount", "data_type": "numeric"},
            {"name": "branch", "data_type": "text"},
        ]}, metadata_fingerprint="m", content_hash="c", embedding_config_id="e",
        catalog_version="v", rules_version="r",
    )
    return replace(base, **updates)


def memory_repo(*entries):
    repo = InMemorySemanticRepository(dimensions=2)
    for item in entries:
        repo.apply_changes(
            tenant_id=item.tenant_id, source_id=item.source_id,
            upserts=[IndexedRecord(item, (1.0, 0.0))], retire_ids=[],
        )
    return repo


def test_catalog_filters_ids_even_when_view_name_matches():
    repo = memory_repo(
        entry(),
        entry(entry_id="other-schema", schema_name="secret",
              schema_qualified_name="secret.v_sales", object_ref="view:secret.v_sales"),
        entry(entry_id="other-source", source_id="source-b"),
        entry(entry_id="other-tenant", tenant_id="tenant-b"),
    )
    scoped = resolve_scoped_catalog(context(), repo)
    assert scoped.source_id == "source-a"
    [allowed] = scoped.prompt_entries()
    assert allowed.view == "approved.v_sales"
    assert [col.name for col in allowed.columns] == ["amount", "branch"]
    assert repo.list_active_views(tenant_id="tenant-a", allowed_entry_ids=[]) == []


@pytest.mark.parametrize("updates", [
    {"entry_id": "recreated"},
    {"classification": "restricted"},
    {"classification": "blacklist"},
    {"indexing_state": "retired"},
    {"schema_name": "secret", "schema_qualified_name": "secret.v_sales"},
    {"source_id": "source-b"},
    {"tenant_id": "tenant-b"},
    {"entry_type": "table"},
])
def test_stale_or_changed_grant_never_falls_back(updates):
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(), memory_repo(entry(**updates)))


def test_empty_permissions_and_multisource_are_denied():
    repo = memory_repo(entry())
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(views=()), repo)
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(permissions=frozenset({CHAT_USE})), repo)
    second = replace(GRANT, source_id="source-b", entry_id="second")
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(views=(GRANT, second)), repo)
    assert resolve_scoped_catalog(context(views=(GRANT, second)), repo,
                                  source_id="source-a").source_id == "source-a"


def test_repository_exception_does_not_use_demo_catalog():
    def unavailable(**kwargs):
        raise RuntimeError("internal source connection detail")

    with pytest.raises(AuthorizationError) as exc:
        resolve_scoped_catalog(context(), SimpleNamespace(list_active_views=unavailable))
    assert "connection detail" not in str(exc.value)


def test_repository_boundary_rejects_unexpected_id():
    repo = SimpleNamespace(list_active_views=lambda **kw: [entry(entry_id="ungranted")])
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(), repo)


@pytest.mark.parametrize("missing", [
    SQL_QUERY, RAG_SEARCH, DOCUMENT_READ, ANALYTICS_USE, REPORT_GENERATE, REPORT_EXPORT,
])
def test_hybrid_export_plan_requires_all_functional_permissions(missing):
    plan = ExecutionPlan(
        "policy_analysis", ("rag_agent", "sql_agent", "analyst_agent", "reporter_agent"), "pdf",
    )
    require_plan_permissions(context(), plan)
    with pytest.raises(AuthorizationError):
        require_plan_permissions(context(permissions=PERMISSIONS - {missing}), plan)


def test_hybrid_chat_report_permission_cannot_be_lost():
    plan = ExecutionPlan("policy_query", ("rag_agent", "sql_agent", "reporter_agent"))
    with pytest.raises(AuthorizationError):
        require_plan_permissions(
            context(permissions=PERMISSIONS - {REPORT_GENERATE}), plan, wants_report=True,
        )


@pytest.fixture
def scoped():
    return resolve_scoped_catalog(context(), memory_repo(entry()))


def test_qualified_grouped_query_keeps_resource_binding(scoped):
    query = validate_scoped_select(
        "SELECT branch, SUM(amount) AS total FROM approved.v_sales "
        "GROUP BY branch ORDER BY total DESC", scoped, max_rows=50,
    )
    assert query.resource_ids == ("granted-id",)
    assert query.source_id == "source-a"
    assert query.max_rows == 50 and "LIMIT 50" in query.sql


def test_count_star_and_explicit_alias(scoped):
    query = validate_scoped_select(
        "SELECT COUNT(*) AS n FROM approved.v_sales AS s WHERE s.amount > 5 LIMIT 7",
        scoped,
    )
    assert query.max_rows == 7


@pytest.mark.parametrize("sql", [
    "SELECT amount FROM v_sales",
    "SELECT amount FROM secret.v_sales",
    "SELECT amount FROM database.approved.v_sales",
    "SELECT * FROM approved.v_sales",
    "SELECT unknown_column FROM approved.v_sales",
    "SELECT secret.amount FROM approved.v_sales",
    "SELECT pg_sleep(1) AS n FROM approved.v_sales",
    "SELECT amount FROM approved.v_sales FOR UPDATE",
    "SELECT amount INTO tmp FROM approved.v_sales",
    "SELECT amount FROM approved.v_sales; SELECT 1",
    "SELECT amount FROM approved.v_sales LIMIT 1001",
    "SELECT amount FROM approved.v_sales LIMIT 1+1",
    "SELECT amount FROM approved.v_sales OFFSET 3",
    "SELECT amount FROM approved.v_sales JOIN secret.v_sales ON TRUE",
    "WITH v_sales AS (SELECT amount FROM secret.v_sales) SELECT amount FROM v_sales",
    "SELECT amount FROM approved.v_sales UNION SELECT amount FROM secret.v_sales",
    "SELECT amount FROM approved.v_sales WHERE amount IN (SELECT amount FROM secret.v_sales)",
    "SELECT amount AS dup, branch AS dup FROM approved.v_sales",
    'SELECT amount FROM "Approved".v_sales',
    "SELECT 1 AS n",
    "DELETE FROM approved.v_sales",
])
def test_sql_profile_rejects_unscoped_or_complex_queries(scoped, sql):
    with pytest.raises(ValueError):
        validate_scoped_select(sql, scoped)


def test_document_grants_are_passed_and_postvalidated():
    calls = []

    def search(scope, vector, **kwargs):
        calls.append((scope, vector, kwargs))
        return [SearchHit("point", 0.9, {
            "tenant_id": "tenant-a", "document_id": "doc-a", "security_level": "عام",
            "document_status": "indexed", "indexing_status": "ready",
        })]

    index = SimpleNamespace(search=search)
    assert search_scoped_documents(context(), index, [1.0, 0.0])
    assert calls[0][2]["allowed_document_ids"] == frozenset({"doc-a"})
    assert search_scoped_documents(context(docs=frozenset()), index, [1.0, 0.0]) == []
    assert len(calls) == 1
    with pytest.raises(AuthorizationError):
        search_scoped_documents(context(permissions=PERMISSIONS - {DOCUMENT_READ}),
                                index, [1.0, 0.0])


@pytest.mark.parametrize("field,value", [
    ("document_id", "ungranted"), ("tenant_id", "tenant-b"), ("security_level", "سري"),
    ("document_status", "withdrawn"), ("indexing_status", "staged"),
])
def test_document_search_rejects_bad_index_result(field, value):
    payload = {
        "tenant_id": "tenant-a", "document_id": "doc-a", "security_level": "عام",
        "document_status": "indexed", "indexing_status": "ready",
    }
    payload[field] = value
    index = SimpleNamespace(search=lambda *a, **kw: [SearchHit("p", 0.9, payload)])
    with pytest.raises(TenantIsolationError):
        search_scoped_documents(context(), index, [1.0, 0.0])



def test_metadata_bound_to_actual_cursor_rows_and_resource(scoped):
    query = validate_scoped_select(
        "SELECT branch, SUM(amount) AS total FROM approved.v_sales GROUP BY branch",
        scoped,
    )
    meta = describe_scoped_rows(
        query, [{"branch": "أ", "total": Decimal("12.30")}],
        returned_columns=("branch", "total"), rows_truncated=False,
    )
    assert meta.source_id == "source-a" and meta.resource_ids == ["granted-id"]
    assert meta.returned_rows == 1
    assert meta.coverage == "complete_for_query" and meta.is_aggregated is True
    assert [(c.name, c.kind, c.unit) for c in meta.columns] == [
        ("branch", "text", None), ("total", "decimal", None),
    ]


def test_metadata_never_guesses_grain_or_completeness(scoped):
    query = validate_scoped_select("SELECT amount FROM approved.v_sales", scoped)
    meta = describe_scoped_rows(
        query, [{"amount": None}], returned_columns=("amount",), rows_truncated=None,
    )
    assert meta.is_aggregated is None and meta.coverage == "unknown"
    assert meta.columns[0].kind == "unknown"
    empty = describe_scoped_rows(
        query, [], returned_columns=("amount",), rows_truncated=False,
    )
    assert empty.returned_rows == 0


def test_metadata_rejects_mismatched_cursor_keys_or_limit(scoped):
    query = validate_scoped_select("SELECT amount FROM approved.v_sales LIMIT 1", scoped)
    with pytest.raises(ValueError):
        describe_scoped_rows(
            query, [{"wrong": 1}], returned_columns=("wrong",), rows_truncated=False,
        )
    with pytest.raises(ValueError):
        describe_scoped_rows(
            query, [{"amount": 1}, {"amount": 2}],
            returned_columns=("amount",), rows_truncated=False,
        )
    with pytest.raises(ValueError):
        describe_scoped_rows(
            query, [{"amount": 1, "hidden": 2}],
            returned_columns=("amount",), rows_truncated=False,
        )


def test_duplicate_semantic_column_metadata_is_not_silently_deduplicated():
    data = {"columns": [
        {"name": "amount", "data_type": "numeric"},
        {"name": "amount", "data_type": "numeric"},
    ]}
    with pytest.raises(AuthorizationError):
        resolve_scoped_catalog(context(), memory_repo(entry(metadata_payload=data)))
