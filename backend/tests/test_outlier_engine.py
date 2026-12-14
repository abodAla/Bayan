"""Reference IQR tests and graph integration; all inputs are synthetic."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents import graph, supervisor
from app.agents.outlier_engine import MAX_OUTLIER_DETAILS
from app.agents.statistics_engine import describe_dataset


def _analyze(values, **kwargs):
    return describe_dataset(
        [{"amount": value} for value in values],
        question=kwargs.pop("question", "اكتشف القيم الشاذة"),
        sql_query=kwargs.pop("sql_query", "SELECT amount FROM v"),
        rows_truncated=kwargs.pop("rows_truncated", False),
        **kwargs,
    )


def _metrics(result):
    return {metric.id: metric for metric in result.analysis.metrics}


def _value(result, key):
    return _metrics(result)[f"iqr-1-{key}"].value


def _warnings(result):
    return {warning.code for warning in result.warnings}


def test_known_vector_exact_quartiles_and_upper_outlier():
    result = _analyze([1, 2, 3, 4, 5, 6, 7, 100])
    assert result.status == "success"
    assert _value(result, "q1") == "2.75"
    assert _value(result, "q3") == "6.25"
    assert _value(result, "width") == "3.5"
    assert _value(result, "lower") == "-2.5"
    assert _value(result, "upper") == "11.5"
    assert _value(result, "count") == "1"
    [flag] = result.analysis.outliers
    assert flag.value == "100"
    assert flag.observation_label == "صف النتيجة رقم 8"
    assert flag.lower == "-2.5" and flag.upper == "11.5"
    assert "لا تثبت خطأً أو احتيالًا" in result.analysis.summary


def test_two_tails_and_original_row_positions():
    result = _analyze([100, 1, 2, 3, -100, 4, 5, 6])
    flags = result.analysis.outliers
    assert [flag.value for flag in flags] == ["100", "-100"]
    assert [flag.observation_label for flag in flags] == [
        "صف النتيجة رقم 1", "صف النتيجة رقم 5",
    ]
    assert _value(result, "count") == "2"
    assert "أعلى" in flags[0].interpretation
    assert "أدنى" in flags[1].interpretation


def test_value_equal_to_fence_is_not_flagged():
    result = _analyze([0, 0, 0, 0, 2, 2, 2, 5])
    assert _value(result, "upper") == "5"
    assert _value(result, "count") == "0"
    assert not result.analysis.outliers


def test_decimal_input_remains_exact():
    values = [Decimal(value) / 10 for value in [1, 2, 3, 4, 5, 6, 7, 100]]
    result = _analyze(values)
    assert _value(result, "q1") == "0.275"
    assert _value(result, "q3") == "0.625"
    assert _value(result, "upper") == "1.15"
    assert result.analysis.outliers[0].value == "10"


def test_constant_series_has_no_flags():
    result = _analyze([10] * 8)
    assert _value(result, "width") == "0"
    assert _value(result, "count") == "0"
    assert result.status == "success"
    assert not result.analysis.outliers


def test_zero_iqr_nonconstant_is_inconclusive():
    result = _analyze([10] * 7 + [100])
    assert _value(result, "width") == "0"
    metric = _metrics(result)["iqr-1-count"]
    assert metric.status == "undefined" and metric.value is None
    assert "outlier_degenerate_iqr" in _warnings(result)
    assert result.status == "partial"
    assert not result.analysis.outliers


def test_minimum_sample_is_based_on_valid_values():
    result = _analyze([1, 2, 3, 4, 5, 6, 100, None])
    metric = _metrics(result)["iqr-1-count"]
    assert metric.value is None and metric.status == "insufficient_data"
    assert "outlier_insufficient_sample" in _warnings(result)
    assert not result.analysis.outliers


def test_missing_invalid_values_do_not_shift_row_labels():
    result = _analyze([None, 1, 2, 3, float("nan"), 4, 5, 6, 7, 100])
    assert result.status == "partial"
    assert _value(result, "count") == "1"
    assert result.analysis.outliers[0].observation_label == "صف النتيجة رقم 10"
    assert {"missing_values", "invalid_numeric_values"} <= _warnings(result)


@pytest.mark.parametrize("truncated", [True, None])
def test_unverified_coverage_blocks_iqr(truncated):
    result = _analyze([1, 2, 3, 4, 5, 6, 7, 100], rows_truncated=truncated)
    assert "outlier_incomplete_coverage" in _warnings(result)
    assert not result.analysis.outliers
    assert not any(key.startswith("iqr-") for key in _metrics(result))


@pytest.mark.parametrize("sql", [
    "SELECT AVG(amount) AS amount FROM v GROUP BY branch",
    "WITH x AS (SELECT amount FROM v) SELECT amount FROM x",
    "",
])
def test_unverified_or_nonadditive_measures_are_not_screened(sql):
    result = _analyze([1, 2, 3, 4, 5, 6, 7, 100], sql_query=sql)
    assert "outlier_measure_unverified" in _warnings(result)
    assert _metrics(result)["iqr-1-count"].status == "undefined"
    assert not result.analysis.outliers


def test_outliers_only_when_requested():
    result = _analyze([1, 2, 3, 4, 5, 6, 7, 100], question="حلل المبيعات")
    assert not result.analysis.outliers
    assert not any(key.startswith("iqr-") for key in _metrics(result))


def test_detail_cap_preserves_true_count_and_warns():
    result = _analyze([1, 2, 3, 4] * 250 + [100] * 60)
    assert _value(result, "count") == "60"
    assert len(result.analysis.outliers) == MAX_OUTLIER_DETAILS
    assert "outlier_details_limited" in _warnings(result)
    assert result.status == "partial"
    assert result.analysis.outliers[0].observation_label == "صف النتيجة رقم 1001"


def test_identifier_and_private_labels_are_not_used_for_flags():
    rows = [
        {"employee_id": i * 100, "employee_name": f"PRIVATE-{i}", "amount": value}
        for i, value in enumerate([1, 2, 3, 4, 5, 6, 7, 100], start=1)
    ]
    result = describe_dataset(
        rows, question="اكتشف القيم المتطرفة",
        sql_query="SELECT employee_id, employee_name, amount FROM v", rows_truncated=False,
    )
    [flag] = result.analysis.outliers
    assert flag.metric_label == "amount"
    assert flag.observation_label == "صف النتيجة رقم 8"
    assert "PRIVATE-" not in result.analysis.model_dump_json()
    assert not any(key.startswith("iqr-1-") for key in _metrics(result))


@pytest.mark.parametrize("question", [
    "اكتشف القيم الشاذة", "اكتشف القيم المتطرفة في المبيعات", "اعرض IQR للمبالغ",
    "اكتشف الانحرافات في الإيرادات", "حدد القيم غير المعتادة في المصروفات",
])
def test_supervisor_routes_outlier_requests(monkeypatch, question):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    assert supervisor.plan_request(question).plan.steps == (
        "sql_agent", "analyst_agent", "reporter_agent",
    )


def test_rest_sse_keep_outlier_details_and_summary(client, monkeypatch):
    from app.api.v1.endpoints import chat as chat_endpoint
    from app.api.v1.endpoints import stream as stream_endpoint

    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )

    def sql(state):
        return {
            "query_results": [{"amount": v} for v in [1, 2, 3, 4, 5, 6, 7, 100]],
            "sql_query": "SELECT amount FROM v", "rows_truncated": False,
            "answer": "SQL result",
            "agent_trace": [{"agent": "sql_agent", "status": "done"}],
        }

    monkeypatch.setattr(graph, "sql_agent_node", sql)
    compiled = graph.build_graph()
    monkeypatch.setattr(chat_endpoint, "bayan_graph", compiled)
    monkeypatch.setattr(stream_endpoint, "bayan_graph", compiled)
    payload = {"question": "اكتشف القيم الشاذة", "conversation_id": "iqr-parity"}
    response = client.post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    rest = response.json()
    with client.stream("POST", "/api/v1/chat/stream", json=payload) as response:
        raw = "".join(response.iter_text())
    finals = [block for block in raw.split("\n\n") if block.startswith("event: final\n")]
    assert len(finals) == 1
    final = json.loads(finals[0].split("data: ", 1)[1])
    for key in ("analysis", "warnings", "answer", "result_status"):
        assert rest[key] == final[key]
    assert final["result_status"] == "success"
    assert final["analysis"]["outliers"][0]["value"] == "100"
    assert final["agents"] == ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"]
