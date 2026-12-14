"""Chart payload tests: real row alignment, bounded display data and safe selection."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents import graph, supervisor
from app.agents.statistics_engine import describe_dataset
from app.schemas.analytics import ChartPayload


def _analyze(rows, question, sql, **kwargs):
    return describe_dataset(
        rows, question=question, sql_query=sql,
        rows_truncated=kwargs.pop("rows_truncated", False), **kwargs,
    )


def _codes(result):
    return {warning.code for warning in result.warnings}


def test_auto_line_sorted_by_actual_period():
    result = _analyze(
        [
            {"month": "2026-03", "amount": 150},
            {"month": "2026-01", "amount": 100},
            {"month": "2026-02", "amount": 120},
        ],
        "اتجاه الإيرادات", "SELECT month, SUM(amount) AS amount FROM v GROUP BY month",
    )
    [chart] = result.analysis.charts
    assert chart.type == "line"
    assert chart.categories == ["2026-01", "2026-02", "2026-03"]
    assert chart.series[0].values == [100.0, 120.0, 150.0]
    assert result.status == "success"


def test_bar_aligns_categories_and_missing_values_without_imputation():
    result = _analyze(
        [
            {"branch": "صنعاء", "amount": Decimal("12.5")},
            {"branch": "عدن", "amount": None},
            {"branch": "تعز", "amount": Decimal("30.25")},
        ],
        "مخطط أعمدة للمبيعات", "SELECT branch, amount FROM v",
    )
    [chart] = result.analysis.charts
    assert chart.type == "bar"
    assert chart.categories == ["صنعاء", "عدن", "تعز"]
    assert chart.series[0].values == [12.5, None, 30.25]
    assert result.status == "partial"


def test_auto_bar_for_category_comparison():
    result = _analyze(
        [{"branch": "أ", "amount": 100}, {"branch": "ب", "amount": 150}],
        "قارن المبيعات بين الفروع", "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    [chart] = result.analysis.charts
    assert chart.type == "bar"
    assert chart.series[0].values == [100.0, 150.0]


def test_pie_is_only_verified_nonnegative_group_values():
    result = _analyze(
        [{"branch": "أ", "amount": 20}, {"branch": "ب", "amount": 80}],
        "رسم دائري لحصة كل فرع", "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    [chart] = result.analysis.charts
    assert chart.type == "pie"
    assert chart.series[0].values == [20.0, 80.0]
    assert "مجموع القيم المسترجعة" in chart.title


@pytest.mark.parametrize(
    ("values", "sql", "truncated"),
    [
        ([0, 0], "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch", False),
        ([-5, 20], "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch", False),
        ([10, None], "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch", False),
        ([10, 20], "SELECT branch, AVG(amount) AS amount FROM v GROUP BY branch", False),
        ([10, 20], "SELECT branch, amount FROM v", False),
        ([10, 20], "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch", True),
    ],
)
def test_pie_rejects_unverified_denominator(values, sql, truncated):
    result = _analyze(
        [{"branch": label, "amount": value} for label, value in zip("أب", values, strict=True)],
        "مخطط دائري للمبالغ", sql, rows_truncated=truncated,
    )
    assert not result.analysis.charts
    assert result.status == "partial"
    assert "chart_requirements_unmet" in _codes(result)


def test_histogram_exact_bins_include_rightmost_edge():
    result = _analyze(
        [{"amount": v} for v in [0, 1, 2, 3, 4, 5, 6, 7, 8]],
        "مدرج تكراري للمبالغ", "SELECT amount FROM v",
    )
    [chart] = result.analysis.charts
    assert chart.type == "histogram"
    assert chart.categories == ["[0, 2)", "[2, 4)", "[4, 6)", "[6, 8]"]
    assert chart.series[0].values == [2.0, 2.0, 2.0, 3.0]
    assert sum(chart.series[0].values) == 9


def test_histogram_counts_all_rows_not_only_display_rows():
    result = _analyze(
        [{"amount": i} for i in range(1000)],
        "مدرج تكراري", "SELECT amount FROM v",
    )
    [chart] = result.analysis.charts
    assert len(chart.categories) == 16
    assert sum(chart.series[0].values) == 1000


def test_constant_histogram_keeps_one_bin():
    result = _analyze(
        [{"amount": 5}] * 20, "مدرج تكراري للمبالغ", "SELECT amount FROM v",
    )
    [chart] = result.analysis.charts
    assert chart.categories == ["5"]
    assert chart.series[0].values == [20.0]


def test_scatter_preserves_pairs_and_never_claims_correlation():
    result = _analyze(
        [
            {"amount": 10, "duration": 5},
            {"amount": 20, "duration": None},
            {"amount": 30, "duration": 8},
        ],
        "مخطط مبعثر للمدة والمبلغ", "SELECT amount, duration FROM v",
    )
    [chart] = result.analysis.charts
    assert chart.type == "scatter"
    assert [(p.x, p.y) for p in chart.series[0].points] == [(10, 5), (30, 8)]
    assert "chart_missing_pairs" in _codes(result)


def test_scatter_does_not_select_arbitrary_pair_of_three_measures():
    result = _analyze(
        [{"x": 1, "y": 2, "z": 3}, {"x": 2, "y": 4, "z": 6}],
        "scatter plot", "SELECT x, y, z FROM v",
    )
    assert not result.analysis.charts
    assert "chart_scatter_requirements" in _codes(result)


def test_line_refuses_gaps_but_auto_can_use_ordered_bars():
    rows = [{"year": 2023, "amount": 10}, {"year": 2025, "amount": 20}]
    sql = "SELECT year, SUM(amount) AS amount FROM v GROUP BY year"
    explicit = _analyze(rows, "رسم خطي للمبيعات", sql)
    assert not explicit.analysis.charts
    assert "chart_temporal_gaps" in _codes(explicit)
    auto = _analyze(rows, "اتجاه المبيعات", sql)
    assert auto.analysis.charts[0].type == "bar"
    assert auto.analysis.charts[0].categories == ["2023", "2025"]


def test_duplicate_or_mixed_dimension_is_not_guessed():
    result = _analyze(
        [
            {"branch": "أ", "department": "س", "amount": 10},
            {"branch": "أ", "department": "ص", "amount": 20},
        ],
        "مخطط أعمدة", "SELECT branch, department, amount FROM v",
    )
    assert not result.analysis.charts
    assert "chart_dimension_missing" in _codes(result)


def test_oversized_coordinates_not_silently_sampled():
    result = _analyze(
        [{"branch": f"B-{i}", "amount": i} for i in range(201)],
        "مخطط أعمدة", "SELECT branch, amount FROM v",
    )
    assert not result.analysis.charts
    assert "chart_point_limit" in _codes(result)


@pytest.mark.parametrize("value", [
    Decimal("9007199254740993"), Decimal("0.123456789123456789"),
])
def test_precision_sensitive_values_never_become_false_chart_coordinates(value):
    result = _analyze(
        [{"branch": "أ", "amount": value}, {"branch": "ب", "amount": 1}],
        "مخطط أعمدة", "SELECT branch, amount FROM v",
    )
    assert not result.analysis.charts
    assert "chart_number_unsafe" in _codes(result)
    assert value == Decimal(next(
        m.value for m in result.analysis.metrics
        if m.id == ("measure-2-max" if value > 1 else "measure-2-min")
    ))


def test_out_of_policy_numeric_values_remain_missing_in_chart():
    result = _analyze(
        [{"branch": "أ", "amount": Decimal("1E-400")}, {"branch": "ب", "amount": 1}],
        "مخطط أعمدة", "SELECT branch, amount FROM v",
    )
    assert "invalid_numeric_values" in _codes(result)
    [chart] = result.analysis.charts
    assert chart.series[0].values == [None, 1.0]


def test_markup_like_measure_alias_is_not_copied_into_chart():
    rows = [{"branch": "أ", "<x>": 1}, {"branch": "ب", "<x>": 2}]
    result = _analyze(rows, "مخطط أعمدة", 'SELECT branch, amount AS "<x>" FROM v')
    assert not result.analysis.charts
    assert "chart_unsafe_labels" in _codes(result)


def test_chart_keeps_each_measure_on_its_own_axis():
    result = _analyze(
        [{"branch": "أ", "amount": 100, "count": 2},
         {"branch": "ب", "amount": 200, "count": 3}],
        "مخطط أعمدة", "SELECT branch, amount, count FROM v",
    )
    assert len(result.analysis.charts) == 2
    assert all(len(chart.series) == 1 for chart in result.analysis.charts)


def test_no_unsolicited_chart_for_plain_descriptive_analysis():
    result = _analyze(
        [{"amount": 1}, {"amount": 2}], "حلل المبالغ", "SELECT amount FROM v",
    )
    assert not result.analysis.charts


def test_chart_type_ambiguity_is_explicit():
    result = _analyze(
        [{"branch": "أ", "amount": 1}, {"branch": "ب", "amount": 2}],
        "رسم دائري وأعمدة", "SELECT branch, amount FROM v",
    )
    assert not result.analysis.charts
    assert "chart_type_ambiguous" in _codes(result)


def test_markup_like_category_is_not_copied_into_chart():
    result = _analyze(
        [{"branch": "<script>bad</script>", "amount": 1}, {"branch": "ب", "amount": 2}],
        "مخطط أعمدة", "SELECT branch, amount FROM v",
    )
    assert not result.analysis.charts


@pytest.mark.parametrize("question", [
    "ارسم المبيعات", "مخطط أعمدة للإيرادات", "مدرج تكراري للمبالغ",
    "مخطط مبعثر للمدة والمبلغ", "رسم دائري للرسوم",
])
def test_chart_intent_routes_to_analyst(monkeypatch, question):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    assert supervisor.plan_request(question).plan.steps == (
        "sql_agent", "analyst_agent", "reporter_agent",
    )


def test_rest_sse_preserve_chart_contract(client, monkeypatch):
    from app.api.v1.endpoints import chat as chat_endpoint
    from app.api.v1.endpoints import stream as stream_endpoint

    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )

    def sql(state):
        return {
            "query_results": [
                {"branch": "أ", "amount": Decimal("10.25")},
                {"branch": "ب", "amount": Decimal("20.5")},
            ],
            "sql_query": "SELECT branch, amount FROM v", "rows_truncated": False,
            "answer": "SQL result",
            "agent_trace": [{"agent": "sql_agent", "status": "done"}],
        }

    monkeypatch.setattr(graph, "sql_agent_node", sql)
    compiled = graph.build_graph()
    monkeypatch.setattr(chat_endpoint, "bayan_graph", compiled)
    monkeypatch.setattr(stream_endpoint, "bayan_graph", compiled)
    payload = {"question": "مخطط أعمدة للمبالغ", "conversation_id": "chart-parity"}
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
    [chart] = final["analysis"]["charts"]
    verified = ChartPayload.model_validate(chart)
    assert verified.series[0].values == [10.25, 20.5]
    assert final["result_status"] == "success"
