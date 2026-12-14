"""Reference cases for ordered periods, groups, shares and denominator guards."""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents import supervisor
from app.agents.statistics_engine import describe_dataset


def _result(rows, question, sql, **kwargs):
    return describe_dataset(
        rows, question=question, sql_query=sql,
        rows_truncated=kwargs.pop("rows_truncated", False), **kwargs,
    )


def _metrics(result):
    return {item.id: item for item in result.analysis.metrics}


def _warnings(result):
    return {warning.code for warning in result.warnings}


def test_temporal_comparison_sorts_periods_not_sql_row_order():
    result = _result(
        [{"year": 2026, "amount": 150}, {"year": 2025, "amount": 100}],
        "ما نسبة التغير في الإيرادات؟",
        "SELECT year, SUM(amount) AS amount FROM v GROUP BY year",
    )
    metrics = _metrics(result)
    difference = metrics["compare-2-temporal-difference"]
    percent = metrics["compare-2-temporal-percent"]
    assert result.status == "success"
    assert difference.value == "50"
    assert percent.value == "50"
    assert percent.comparison.previous_label == "2025"
    assert percent.comparison.previous_value == "100"
    assert percent.comparison.current_label == "2026"
    assert percent.comparison.current_value == "150"


@pytest.mark.parametrize("previous,current", [(0, 20), (-10, 5)])
def test_zero_or_negative_baseline_is_undefined(previous, current):
    result = _result(
        [{"period": "2025-01", "amount": previous}, {"period": "2025-02", "amount": current}],
        "احسب نسبة التغير",
        "SELECT period, SUM(amount) AS amount FROM v GROUP BY period",
    )
    metrics = _metrics(result)
    assert metrics["compare-2-temporal-percent"].value is None
    assert metrics["compare-2-temporal-percent"].status == "undefined"
    assert metrics["compare-2-temporal-difference"].value == str(current - previous)
    assert "invalid_change_baseline" in _warnings(result)


def test_temporal_decrease_with_decimal_values():
    result = _result(
        [
            {"month": "2026-02", "amount": Decimal("75.15")},
            {"month": "2026-01", "amount": Decimal("100.20")},
        ],
        "تطور المبيعات",
        "SELECT month, SUM(amount) AS amount FROM v GROUP BY month",
    )
    assert _metrics(result)["compare-2-temporal-difference"].value == "-25.05"
    assert _metrics(result)["compare-2-temporal-percent"].value == "-25"
    assert "غير متزايدة" in result.analysis.summary


def test_typed_dates_and_gaps_are_explicit():
    result = _result(
        [
            {"date": date(2026, 1, 1), "amount": 100},
            {"date": date(2026, 1, 4), "amount": 120},
        ],
        "اتجاه المبيعات",
        "SELECT date, SUM(amount) AS amount FROM v GROUP BY date",
    )
    assert "temporal_gaps" in _warnings(result)
    assert _metrics(result)["compare-2-temporal-percent"].value == "20"
    assert "أول وآخر فترة متاحة" in _metrics(result)["compare-2-temporal-percent"].scope


@pytest.mark.parametrize("labels", [
    ["يناير", "فبراير"], [1, 2], ["2025-01", "2025"],
    ["2025-01", "2025-01"], ["2025-13", "2025-14"],
])
def test_ambiguous_or_duplicate_periods_are_not_guessed(labels):
    result = _result(
        [{"period": label, "amount": 100 + i} for i, label in enumerate(labels)],
        "نسبة التغير",
        "SELECT period, SUM(amount) AS amount FROM v GROUP BY period",
    )
    assert "temporal_dimension_missing" in _warnings(result)
    assert not any(m.operation == "percent_change" for m in result.analysis.metrics)


def test_category_comparison_does_not_invent_order_or_baseline():
    result = _result(
        [{"branch": "عدن", "amount": 120}, {"branch": "صنعاء", "amount": 80}],
        "قارن المبيعات بين الفرعين",
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    assert _metrics(result)["compare-2-group-gap"].value == "40"
    assert "عدن" in result.analysis.summary
    assert "صنعاء" in result.analysis.summary
    assert not any(m.operation == "percent_change" for m in result.analysis.metrics)


def test_category_ties_are_not_arbitrarily_ranked():
    result = _result(
        [
            {"branch": "أ", "amount": 100},
            {"branch": "ب", "amount": 100},
            {"branch": "ج", "amount": 50},
        ],
        "قارن المبيعات",
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    assert _metrics(result)["compare-2-group-gap"].value == "50"
    assert "(أ, ب)" in result.analysis.summary


def test_share_uses_returned_group_total_only():
    result = _result(
        [
            {"branch": "أ", "amount": 50},
            {"branch": "ب", "amount": 30},
            {"branch": "ج", "amount": 20},
        ],
        "ما نسبة مساهمة كل فرع؟",
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    shares = [m for m in result.analysis.metrics if m.operation == "share"]
    assert [m.value for m in shares] == ["50", "30", "20"]
    assert sum(Decimal(m.value) for m in shares) == Decimal(100)
    assert all("المقام مجموع القيم المسترجعة (100)" in m.scope for m in shares)
    assert "ليست نسبة من إجمالي المؤسسة" in result.analysis.summary


@pytest.mark.parametrize("values", [[0, 0], [-5, 20], [10, None]])
def test_share_does_not_make_up_denominator(values):
    result = _result(
        [{"branch": label, "amount": value} for label, value in zip("أب", values, strict=True)],
        "حصة كل فرع",
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    assert not any(m.operation == "share" for m in result.analysis.metrics)
    assert result.status == "partial"


@pytest.mark.parametrize("sql", [
    "SELECT branch, amount FROM v",
    "SELECT branch, COUNT(DISTINCT customer) AS amount FROM v GROUP BY branch",
    "SELECT branch, AVG(amount) AS amount FROM v GROUP BY branch",
    "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch HAVING SUM(amount)>0",
])
def test_nonadditive_or_unverified_share_is_blocked(sql):
    result = _result(
        [{"branch": "أ", "amount": 10}, {"branch": "ب", "amount": 20}],
        "حصة كل فرع", sql,
    )
    assert not any(m.operation == "share" for m in result.analysis.metrics)
    assert result.status == "partial"


@pytest.mark.parametrize("question,rows,sql", [
    (
        "نسبة التغير",
        [{"year": 2025, "amount": 10}, {"year": 2026, "amount": 20}],
        "SELECT year, SUM(amount) AS amount FROM v GROUP BY year",
    ),
    (
        "حصة كل فرع",
        [{"branch": "أ", "amount": 10}, {"branch": "ب", "amount": 20}],
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    ),
])
def test_truncated_data_blocks_denominator_and_endpoints(question, rows, sql):
    result = _result(rows, question, sql, rows_truncated=True)
    assert result.status == "partial"
    assert "comparison_incomplete_coverage" in _warnings(result)
    assert not any(m.operation in ("share", "percent_change") for m in result.analysis.metrics)


def test_mixed_currency_is_not_compared():
    result = _result(
        [
            {"year": 2025, "amount": 100, "currency": "YER"},
            {"year": 2026, "amount": 100, "currency": "USD"},
        ],
        "نسبة التغير",
        "SELECT year, currency, amount FROM v",
    )
    assert "mixed_measure_units" in _warnings(result)
    assert len(result.analysis.metrics) == 1
    assert not any(
        m.operation in ("sum", "mean", "percent_change") for m in result.analysis.metrics
    )


def test_supervisor_routes_share_to_analyst(monkeypatch):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    plan = supervisor.plan_request("ما نسبة مساهمة كل فرع من المبيعات؟").plan
    assert plan.steps == ("sql_agent", "analyst_agent", "reporter_agent")


def test_comparison_of_periods_without_explicit_growth_keyword():
    result = _result(
        [
            {"period": Decimal("2025"), "amount": 100},
            {"period": Decimal("2026"), "amount": 125},
        ],
        "قارن الإيرادات بين الفترتين",
        "SELECT period, SUM(amount) AS amount FROM v GROUP BY period",
    )
    assert _metrics(result)["compare-2-temporal-percent"].value == "25"
    assert not any(m.id.startswith("measure-1-") for m in result.analysis.metrics)


def test_share_by_period_does_not_imply_temporal_growth():
    result = _result(
        [{"month": "2026-01", "amount": 25}, {"month": "2026-02", "amount": 75}],
        "حصة كل شهر من المبيعات",
        "SELECT month, SUM(amount) AS amount FROM v GROUP BY month",
    )
    assert [m.value for m in result.analysis.metrics if m.operation == "share"] == ["25", "75"]
    assert not any(m.operation == "percent_change" for m in result.analysis.metrics)


def test_generic_percentages_do_not_assume_share_denominator():
    result = _result(
        [{"branch": "أ", "amount": 100}, {"branch": "ب", "amount": 200}],
        "أريد النسب المئوية",
        "SELECT branch, SUM(amount) AS amount FROM v GROUP BY branch",
    )
    assert "ratio_denominator_unspecified" in _warnings(result)
    assert not any(m.operation == "share" for m in result.analysis.metrics)


def test_unknown_currency_does_not_allow_aggregate():
    result = _result(
        [{"amount": 10, "currency": None}, {"amount": 20, "currency": "USD"}],
        "حلل المبالغ",
        "SELECT amount, currency FROM v",
    )
    assert "mixed_measure_units" in _warnings(result)
    assert len(result.analysis.metrics) == 1
