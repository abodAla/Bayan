"""AK-03: mathematical reference checks and evidence-preserving integration."""

import json
from decimal import Decimal, localcontext
from types import SimpleNamespace

import pytest

from app.agents import graph, reporter_agent, supervisor
from app.agents.analyst_agent import analyst_agent_node
from app.agents.contracts import ColumnMeta, DatasetMeta
from app.agents.statistics_engine import (
    MAX_ANALYSIS_ROWS,
    decimal_text,
    describe_dataset,
)


def _metrics(result):
    return {m.id: m for m in result.analysis.metrics}


def _value(result, key):
    return _metrics(result)[key].value


def _codes(result):
    return {warning.code for warning in result.warnings}


def _describe(values, **kwargs):
    return describe_dataset(
        [{"amount": value} for value in values],
        rows_truncated=kwargs.pop("rows_truncated", False),
        sql_query=kwargs.pop("sql_query", "SELECT amount FROM allowed_view"),
        **kwargs,
    )


def test_exact_decimal_descriptive_statistics():
    result = _describe([Decimal("0.1"), Decimal("0.2"), Decimal("0.3")])
    assert result.status == "success"
    assert result.analysis.coverage == "complete_for_query"
    assert _value(result, "returned_rows") == "3"
    assert _value(result, "measure-1-sum") == "0.6"
    assert _value(result, "measure-1-mean") == "0.2"
    assert _value(result, "measure-1-median") == "0.2"
    assert _value(result, "measure-1-min") == "0.1"
    assert _value(result, "measure-1-max") == "0.3"
    assert _value(result, "measure-1-range") == "0.2"
    with localcontext() as ctx:
        ctx.prec = 28
        expected = (Decimal("0.02") / Decimal(3)).sqrt()
    assert Decimal(_value(result, "measure-1-stddev")) == expected


@pytest.mark.parametrize(
    ("values", "total", "mean", "median", "stddev"),
    [
        ([-2, -2, 2, 2], "0", "0", "0", "2"),
        ([0, 0, 0], "0", "0", "0", "0"),
        ([5], "5", "5", "5", "0"),
        ([1, 2, 3, 4], "10", "2.5", "2.5", "1.118033988749894848204586834"),
    ],
)
def test_known_vectors(values, total, mean, median, stddev):
    result = _describe(values)
    assert _value(result, "measure-1-sum") == total
    assert _value(result, "measure-1-mean") == mean
    assert _value(result, "measure-1-median") == median
    assert _value(result, "measure-1-stddev") == stddev


def test_precision_preserved_beyond_javascript_safe_integer():
    a = Decimal("9007199254740993.123456789123456789")
    b = Decimal("0.000000000000000001")
    result = _describe([a, b])
    assert _value(result, "measure-1-sum") == "9007199254740993.12345678912345679"
    assert _value(result, "measure-1-max") == str(a)
    assert decimal_text(Decimal("-0.00")) == "0"
    assert decimal_text(Decimal("1E-20")) == "0.00000000000000000001"


def test_missing_and_nonfinite_are_never_zero_imputed():
    result = _describe([10, None, Decimal("NaN"), float("inf"), 20])
    assert result.status == "partial"
    assert _value(result, "measure-1-valid") == "2"
    assert _value(result, "measure-1-missing") == "1"
    assert _value(result, "measure-1-invalid") == "2"
    assert _value(result, "measure-1-sum") == "30"
    assert _value(result, "measure-1-mean") == "15"
    assert {"missing_values", "invalid_numeric_values"} <= _codes(result)


def test_excludes_identifiers_dates_booleans_and_numeric_strings():
    rows = [
        {"studentId": 1, "year": 2025, "phone": 777123456, "flag": True,
         "code": "101", "amount": 10},
        {"studentId": 2, "year": 2026, "phone": 777123457, "flag": False,
         "code": "102", "amount": 30},
    ]
    result = describe_dataset(
        rows, rows_truncated=False,
        sql_query="SELECT studentId, year, phone, flag, code, amount FROM v",
    )
    labels = [metric.label for metric in result.analysis.metrics]
    assert not any(name in label for label in labels for name in ("studentId", "year", "phone"))
    assert _value(result, "measure-6-sum") == "40"
    assert _value(result, "measure-6-mean") == "20"


def test_mixed_types_are_not_coerced():
    result = _describe([10, "20", True])
    assert result.status == "partial"
    assert "mixed_column" in _codes(result)
    assert "measure-1-mean" not in _metrics(result)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT AVG(amount) AS amount FROM v GROUP BY category",
        "SELECT COUNT(DISTINCT customer_id) AS amount FROM v GROUP BY category",
        "SELECT SUM(paid) / SUM(due) AS amount FROM v GROUP BY category",
        "WITH x AS (SELECT AVG(amount) AS amount FROM v) SELECT amount FROM x",
    ],
)
def test_no_sum_or_unweighted_mean_of_aggregates(sql):
    result = _describe([20, 40], sql_query=sql)
    assert "measure-1-sum" not in _metrics(result)
    assert "measure-1-mean" not in _metrics(result)
    assert _value(result, "measure-1-min") == "20"
    assert _value(result, "measure-1-max") == "40"
    assert result.status == "partial"


def test_group_totals_labeled_as_returned_values_not_institution_total():
    result = _describe([20, 40], sql_query="SELECT SUM(amount) AS amount FROM v GROUP BY branch")
    assert _value(result, "measure-1-sum") == "60"
    assert _value(result, "measure-1-mean") == "30"
    assert "الصفوف المسترجعة" in _metrics(result)["measure-1-sum"].scope
    assert "لا يمثل إجمالي المؤسسة" in result.analysis.summary


def test_metadata_used_without_inventing_source_or_currency():
    metadata = DatasetMeta(
        source_id="source-test", resource_ids=["resource-test"],
        columns=[
            ColumnMeta(name="amount", label="المبلغ", kind="decimal", unit="ريال"),
            ColumnMeta(name="period", label="الفترة", kind="category"),
        ],
        returned_rows=2, coverage="complete_for_query", scope_description="فرع تجريبي",
        is_aggregated=False,
    )
    result = describe_dataset(
        [{"amount": Decimal("10.1"), "period": 1}, {"amount": Decimal("20.2"), "period": 2}],
        metadata=metadata, rows_truncated=False,
    )
    assert _value(result, "measure-1-sum") == "30.3"
    assert _metrics(result)["measure-1-sum"].unit == "ريال"
    assert "فرع تجريبي" in _metrics(result)["measure-1-sum"].scope
    assert "measure-2-min" not in _metrics(result)
    assert "source-test" not in result.analysis.model_dump_json()


def test_metadata_mismatch_stops_computation():
    metadata = DatasetMeta(
        source_id="s", resource_ids=["r"],
        columns=[ColumnMeta(name="amount", label="Amount", kind="number")],
        returned_rows=3, coverage="complete_for_query", scope_description="test",
    )
    result = _describe([10, 20], metadata=metadata)
    assert result.status == "partial"
    assert result.analysis.coverage == "unknown"
    assert "metadata_mismatch" in _codes(result)
    assert len(result.analysis.metrics) == 1


def test_truncation_never_claims_complete_coverage():
    result = _describe([10, 20], rows_truncated=True)
    assert result.status == "partial"
    assert result.analysis.coverage == "truncated"
    assert "truncated_data" in _codes(result)
    assert _value(result, "measure-1-sum") == "30"


def test_display_cap_does_not_truncate_statistical_input():
    result = _describe(list(range(1, 101)))
    assert _value(result, "returned_rows") == "100"
    assert _value(result, "measure-1-sum") == "5050"
    assert result.analysis.coverage == "complete_for_query"


def test_empty_and_all_missing_not_false_zero():
    empty = describe_dataset([])
    assert empty.status == "empty"
    assert empty.analysis is None
    result = _describe([None, None])
    assert result.status == "partial"
    assert "no_numeric_measures" in _codes(result)
    assert "measure-1-sum" not in _metrics(result)


def test_oversized_input_is_not_silently_sampled():
    result = describe_dataset([{"amount": 1}] * (MAX_ANALYSIS_ROWS + 1))
    assert result.status == "partial"
    assert "analysis_input_limit" in _codes(result)
    assert len(result.analysis.metrics) == 1


def test_overlarge_decimal_is_rejected_without_overflow():
    result = _describe([Decimal("1E+9999"), Decimal("1.5")])
    assert _value(result, "measure-1-valid") == "1"
    assert _value(result, "measure-1-invalid") == "1"
    assert _value(result, "measure-1-sum") == "1.5"


def test_trend_and_causal_requests_are_explicitly_incomplete():
    result = _describe([10, 20], question="لماذا تطورت الإيرادات؟")
    assert result.status == "partial"
    assert {"temporal_dimension_missing", "inference_pending"} <= _codes(result)
    assert result.analysis.charts == []
    assert result.analysis.outliers == []


def test_comparison_range_is_not_a_percentage_or_causal_claim():
    result = _describe([-10, 30], question="قارن المبالغ")
    assert _value(result, "measure-1-range") == "40"
    assert all(m.operation != "percent_change" for m in result.analysis.metrics)
    one = _describe([10], question="قارن المبالغ")
    assert "comparison_insufficient_data" in _codes(one)


def test_analyst_skips_failed_evidence():
    result = analyst_agent_node({"query_results": [{"amount": 1}], "error": "db"})
    assert "analysis" not in result
    assert result["agent_trace"][0]["status"] == "skipped"


def test_real_mode_reporter_does_not_rewrite_calculated_numbers(monkeypatch):
    result = analyst_agent_node({
        "question": "قارن المبالغ",
        "query_results": [{"amount": 10}, {"amount": 20}],
        "sql_query": "SELECT amount FROM v", "rows_truncated": False,
    })
    monkeypatch.setattr(
        reporter_agent, "get_settings", lambda: SimpleNamespace(llm_provider="gemini")
    )

    def no_model(*args):
        pytest.fail("Reporter must preserve the deterministic computed answer")

    monkeypatch.setattr(reporter_agent, "get_llm", no_model)
    final = reporter_agent.reporter_agent_node({
        "query_results": [{"amount": 10}, {"amount": 20}], **result,
    })
    assert final["answer"] == result["answer"]


def test_compiled_graph_and_rest_sse_preserve_exact_metrics(client, monkeypatch):
    from app.api.v1.endpoints import chat as chat_endpoint
    from app.api.v1.endpoints import stream as stream_endpoint

    monkeypatch.setattr(supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock"))

    def sql(state):
        return {
            "query_results": [{"amount": Decimal("0.1")}, {"amount": Decimal("0.2")}],
            "sql_query": "SELECT amount FROM v", "rows_truncated": False,
            "answer": "SQL result",
            "agent_trace": [{"agent": "sql_agent", "status": "done"}],
        }

    monkeypatch.setattr(graph, "sql_agent_node", sql)
    compiled = graph.build_graph()
    monkeypatch.setattr(chat_endpoint, "bayan_graph", compiled)
    monkeypatch.setattr(stream_endpoint, "bayan_graph", compiled)
    payload = {"question": "قارن المبالغ", "conversation_id": "statistics-parity"}
    response = client.post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    rest = response.json()
    with client.stream("POST", "/api/v1/chat/stream", json=payload) as response:
        raw = "".join(response.iter_text())
    finals = [
        block for block in raw.split("\n\n") if block.startswith("event: final\n")
    ]
    assert len(finals) == 1
    final = json.loads(finals[0].split("data: ", 1)[1])
    for key in ("answer", "table", "analysis", "warnings", "result_status"):
        assert rest[key] == final[key]
    assert final["result_status"] == "success"
    metrics = {m["id"]: m["value"] for m in final["analysis"]["metrics"]}
    assert metrics["measure-1-sum"] == "0.3"
    assert metrics["measure-1-mean"] == "0.15"
    assert final["agents"] == ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"]
