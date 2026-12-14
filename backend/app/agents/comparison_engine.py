"""Comparisons over labeled, aligned SQL observations (not institutional estimates).

Temporal order is derived from typed dates or unambiguous ISO/year labels. A share
is defined only over returned additive groups; no invented total or baseline.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

import sqlglot
from sqlglot import exp

from app.agents.contracts import DatasetMeta
from app.agents.intent_rules import normalize_intent
from app.agents.numeric_precision import decimal_text
from app.schemas.analytics import (
    Coverage,
    MetricComparison,
    MetricItem,
    MetricOperation,
    MetricStatus,
    WarningItem,
)

MAX_COMPARISON_GROUPS = 24
MAX_COMPARISON_MEASURES = 4
MAX_DIMENSION_LABEL = 100

_TEMPORAL = re.compile(r"اتجاه|تطور|نمو|تغير|مقارنة\s+زمنية|trend|growth")
_SHARE = re.compile(
    r"نسبة\s+مساهمة|حصة\s+كل|نسبة\s+كل[^؟?؛.]{0,80}من\s+(?:اجمالي|مجموع)|share of"
)
_UNSPECIFIED_RATIO = re.compile(r"نسبة\s+كل|النسب\s+المئوية")
_COMPARE = re.compile(r"قارن|مقارن[هة]|فرق|فارق")
_EXPLICIT_GROUPS = re.compile(r"بين\s+|حسب\s+|لكل\s+|كل\s+فرع|كل\s+قسم")
_TIME_NAMES = {
    "date", "period", "month", "year", "quarter", "month_start", "period_start",
    "report_date", "sales_date", "report_month", "report_year", "sales_month",
    "batch_name", "cohort_year", "الفترة", "التاريخ", "الشهر", "السنة",
    "العام", "الربع", "الدفعة",
}
_CATEGORY_NAMES = {
    "branch", "branch_name", "department", "department_name", "category",
    "category_name", "product_category", "region", "region_name", "city",
    "program", "program_name", "faculty", "faculty_name", "gender",
    "status", "shipment_status", "order_status", "segment",
    "الفرع", "القسم", "الفئة", "المنطقة", "المدينة", "البرنامج",
    "الكلية", "الجنس", "الحالة", "التصنيف",
}
_UNIT_NAMES = {
    "currency", "currency_code", "currency_id", "unit", "unit_code", "unit_name",
    "unit_of_measure", "uom", "uom_id", "العملة", "رمز العملة", "وحدة القياس", "الوحدة",
}
_YEAR = re.compile(r"[1-9]\d{3}")
_MONTH = re.compile(r"([1-9]\d{3})-(0[1-9]|1[0-2])")
_QUARTER = re.compile(r"([1-9]\d{3})-[Qq]([1-4])")
_DAY = re.compile(r"[1-9]\d{3}-\d{2}-\d{2}")


@dataclass(frozen=True, slots=True)
class MeasureSeries:
    index: int
    column: str
    label: str
    unit: str | None
    values: tuple[Decimal, ...]  # empty when the source measure is incomplete
    additive: bool  # direct recognized SUM/COUNT, not merely a numeric name


@dataclass(frozen=True, slots=True)
class ComparisonResult:
    metrics: list[MetricItem]
    warnings: list[WarningItem]
    summary: list[str]


@dataclass(frozen=True, slots=True)
class Dimension:
    column: str
    labels: tuple[str, ...]
    order: tuple[int, ...]  # row indices; temporal order when grain is present
    grain: str | None
    ordinals: tuple[int, ...] = ()


def _name(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value)
    return normalize_intent(value).replace("-", "_")


def is_dimension_column(name: str, label: str) -> bool:
    """Dimension codes must not accidentally enter arithmetic as measures."""
    tokens = {_name(name), _name(label)}
    return bool(tokens & (_TIME_NAMES | _CATEGORY_NAMES | _UNIT_NAMES))


def incompatible_units(rows: list[dict[str, Any]], metadata: DatasetMeta | None) -> bool:
    """A varying/unknown explicit unit column blocks cross-row arithmetic."""
    columns = {col.name: col for col in metadata.columns} if metadata else {}
    for name in rows[0]:
        col = columns.get(name)
        if not ({_name(name), _name(col.label) if col else ""} & _UNIT_NAMES):
            continue
        first = rows[0].get(name)
        if first is None or isinstance(first, bool) or (
            isinstance(first, str) and not first.strip()
        ):
            return True
        if any(row.get(name) != first for row in rows[1:]):
            return True
    return False


def _label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if (
        not text or len(text) > MAX_DIMENSION_LABEL
        or any(unicodedata.category(c).startswith("C") for c in text)
    ):
        return None
    return text


def _period(value: object) -> tuple[str, int, str] | None:
    """Accept only unambiguous values; month numbers and month names lack a year."""
    if isinstance(value, datetime):
        # Do not silently discard timestamps/timezone information.
        if value.tzinfo is not None or value.time() != time.min:
            return None
        value = value.date()
    if isinstance(value, date):
        return "day", value.toordinal(), value.isoformat()
    if isinstance(value, (int, Decimal)) and not isinstance(value, bool):
        if isinstance(value, Decimal) and not value.is_finite():
            return None
        if not 1000 <= value <= 9999 or value != int(value):
            return None
        year = int(value)
        return "year", year, str(year)
    if not isinstance(value, str) or len(value) > 20:
        return None
    text = normalize_intent(value).upper()
    if _YEAR.fullmatch(text):
        return "year", int(text), text
    match = _MONTH.fullmatch(text)
    if match:
        year, month = map(int, match.groups())
        return "month", year * 12 + month, text
    match = _QUARTER.fullmatch(text)
    if match:
        year, quarter = map(int, match.groups())
        return "quarter", year * 4 + quarter, text
    if _DAY.fullmatch(text):
        try:
            day = date.fromisoformat(text)
        except ValueError:
            return None
        return "day", day.toordinal(), day.isoformat()
    return None


def resolve_dimension(
    rows: list[dict[str, Any]], metadata: DatasetMeta | None, temporal: bool,
) -> Dimension | None:
    columns = {col.name: col for col in metadata.columns} if metadata else {}
    candidates: list[str] = []
    for name in rows[0]:
        col = columns.get(name)
        tokens = {_name(name), _name(col.label) if col else ""}
        if temporal:
            if tokens & _TIME_NAMES or (col and col.kind in ("date", "datetime")):
                candidates.append(name)
        elif tokens & _CATEGORY_NAMES:
            if not col or col.kind in ("category", "text", "unknown"):
                candidates.append(name)
    # Never choose an arbitrary dimension when more than one is plausible.
    if len(candidates) != 1:
        return None
    name = candidates[0]
    if temporal:
        parsed = [_period(row.get(name)) for row in rows]
        if any(item is None for item in parsed):
            return None
        periods = [item for item in parsed if item is not None]
        grains = {item[0] for item in periods}
        ordinals = tuple(item[1] for item in periods)
        if len(grains) != 1 or len(set(ordinals)) != len(rows):
            return None
        return Dimension(
            name, tuple(item[2] for item in periods),
            tuple(sorted(range(len(rows)), key=ordinals.__getitem__)),
            periods[0][0], ordinals,
        )
    labels = [_label(row.get(name)) for row in rows]
    if any(label is None for label in labels):
        return None
    clean = tuple(label for label in labels if label is not None)
    if len({unicodedata.normalize("NFKC", label).casefold() for label in clean}) != len(rows):
        return None
    return Dimension(name, clean, tuple(range(len(rows))), None)


def other_dimensions_vary(
    rows: list[dict[str, Any]], dimension: Dimension, measure_columns: set[str],
) -> bool:
    """Do not compare different currencies, segments or unidentified dimensions."""
    ignored = {dimension.column, *measure_columns}
    for name in rows[0]:
        if name in ignored:
            continue
        first = rows[0].get(name)
        if any(row.get(name) != first for row in rows[1:]):
            return True
    return False


def grouped_additive_query(sql: str, dimension: str, measure: str) -> bool:
    """Recognize one simple GROUP BY column and direct SUM/COUNT projection.

    This is syntax-based evidence of returned groups, not proof of source
    currency, tenant-wide coverage, business additivity, or authorization.
    """
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except (ValueError, sqlglot.errors.SqlglotError):
        return False
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return False
    query = statements[0]
    if query.find(exp.CTE, exp.Subquery, exp.Window, exp.Union, exp.Join):
        return False
    if any(query.args.get(key) for key in ("distinct", "having", "offset")):
        return False
    group = query.args.get("group")
    if not group or len(group.expressions) != 1 or any(
        group.args.get(key) for key in ("rollup", "cube", "grouping_sets")
    ):
        return False
    group_column = group.expressions[0]
    if not isinstance(group_column, exp.Column):
        return False
    selected = {item.alias_or_name: item for item in query.selects}
    if len(selected) != len(query.selects):
        return False
    if dimension not in selected or measure not in selected:
        return False
    dim_expr = selected[dimension]
    value_expr = selected[measure]
    if isinstance(dim_expr, exp.Alias):
        dim_expr = dim_expr.this
    if isinstance(value_expr, exp.Alias):
        value_expr = value_expr.this
    if not isinstance(dim_expr, exp.Column) or group_column.name not in (
        dimension, dim_expr.name,
    ):
        return False
    return (
        isinstance(value_expr, (exp.Sum, exp.Count))
        and not value_expr.find(exp.Distinct, exp.Div, exp.Window)
        and len(list(value_expr.find_all(exp.AggFunc))) == 1
    )


def _metric(
    measure: MeasureSeries, suffix: str, label: str, operation: MetricOperation,
    scope: str, value: Decimal | None, *,
    unit: str | None = None, derived: bool = False,
    status: MetricStatus = "computed", comparison: MetricComparison | None = None,
) -> MetricItem:
    return MetricItem(
        id=f"compare-{measure.index}-{suffix}", label=label,
        operation=operation, scope=scope, unit=unit, status=status,
        value=decimal_text(value, derived=derived) if value is not None else None,
        comparison=comparison,
    )


def compare_dataset(
    rows: list[dict[str, Any]], series: list[MeasureSeries], *,
    question: str, metadata: DatasetMeta | None, coverage: Coverage, sql_query: str,
) -> ComparisonResult:
    result = ComparisonResult([], [], [])

    def warn(code: str, message: str) -> None:
        if not any(item.code == code for item in result.warnings):
            result.warnings.append(WarningItem(code=code, message=message))

    normalized = normalize_intent(question)
    temporal = bool(_TEMPORAL.search(normalized))
    share = bool(_SHARE.search(normalized))
    compare = bool(_COMPARE.search(normalized))
    if not share and _UNSPECIFIED_RATIO.search(normalized):
        warn(
            "ratio_denominator_unspecified",
            "لم يتحدد بسط النسبة ومقامها؛ لم تُفترض نسبة مساهمة.",
        )
    if not (temporal or share or compare):
        return result
    if len(rows) < 2:
        if temporal or share:
            warn("comparison_insufficient_data", "يلزم صفان على الأقل لحساب المقارنة أو النسبة.")
        return result

    dimension = resolve_dimension(rows, metadata, temporal)
    if dimension is None and not temporal:
        # A comparison can use an actual time dimension even if the question
        # says only "compare"; a share by period need not request growth.
        ordered_dimension = resolve_dimension(rows, metadata, True)
        if ordered_dimension is not None:
            dimension = ordered_dimension
            temporal = compare
    if dimension is None:
        if temporal:
            warn(
                "temporal_dimension_missing",
                "تعذر تحديد فترات زمنية فريدة ومتجانسة؛ لم تُحسب نسبة التغير.",
            )
        elif share or (compare and _EXPLICIT_GROUPS.search(normalized)):
            warn(
                "comparison_dimension_missing",
                "تعذر تحديد فئات فريدة للمقارنة؛ لم تُفترض فئة أو مقام.",
            )
        # Generic comparison without group labels retains descriptive range only.
        return result
    if len(rows) > MAX_COMPARISON_GROUPS:
        warn("comparison_group_limit", "عدد الفئات يتجاوز حد المقارنة التفصيلية؛ لم تُختصر العينة.")
        return result
    if other_dimensions_vary(rows, dimension, {measure.column for measure in series}):
        warn(
            "comparison_mixed_dimensions",
            "توجد أبعاد أو وحدات أخرى متغيرة؛ تعذر إجراء مقارنة أحادية متجانسة.",
        )
        return result
    if (temporal or share) and coverage != "complete_for_query":
        warn(
            "comparison_incomplete_coverage",
            "اكتمال الصفوف غير مؤكد؛ لم تُحسب نسبة التغير أو المساهمة.",
        )
        return result
    if not series:
        warn("comparison_no_measures", "لا توجد مقاييس قابلة للمقارنة ذات وصف رقمي موثوق.")
        return result
    if len(series) > MAX_COMPARISON_MEASURES:
        warn("comparison_measure_limit", "حُسبت المقارنات لأول أربعة مقاييس فقط.")

    scope = f"الفئات المسترجعة من الاستعلام ({len(rows)} صف)؛ البعد: {dimension.column}"
    for measure in series[:MAX_COMPARISON_MEASURES]:
        if len(measure.values) != len(rows):
            warn("comparison_missing_values", "حُجبت المقارنة لبعض المقاييس لوجود قيم مفقودة.")
            continue
        labels = dimension.labels
        values = measure.values

        with localcontext() as ctx:
            ctx.prec = 512
            ctx.rounding = ROUND_HALF_EVEN
            if temporal:
                first, last = dimension.order[0], dimension.order[-1]
                previous, current = values[first], values[last]
                change = current - previous
                evidence = MetricComparison(
                    previous_label=labels[first], current_label=labels[last],
                    previous_value=decimal_text(previous), current_value=decimal_text(current),
                )
                interval_scope = f"{scope}؛ أول وآخر فترة متاحة ({labels[first]}–{labels[last]})"
                result.metrics.append(_metric(
                    measure, "temporal-difference",
                    f"التغير المطلق — {measure.label}", "difference", interval_scope,
                    change, unit=measure.unit, comparison=evidence,
                ))
                percent = change / previous * 100 if previous > 0 else None
                result.metrics.append(_metric(
                    measure, "temporal-percent", f"نسبة التغير — {measure.label}",
                    "percent_change", interval_scope, percent, unit="%",
                    derived=True, status="computed" if percent is not None else "undefined",
                    comparison=evidence,
                ))
                description = (
                    f"• {measure.label}: من {decimal_text(previous)} ({labels[first]}) "
                    f"إلى {decimal_text(current)} ({labels[last]})؛ "
                    f"التغير المطلق {decimal_text(change)}"
                )
                if percent is not None:
                    description += f"؛ نسبة التغير {decimal_text(percent, derived=True)}%."
                else:
                    description += "؛ النسبة غير معرفة لأن الأساس صفر أو سالب."
                    warn(
                        "invalid_change_baseline",
                        "لم تُحسب نسبة التغير عندما كانت قيمة البداية صفرًا أو سالبة.",
                    )
                ordered = [values[index] for index in dimension.order]
                differences = [b - a for a, b in zip(ordered, ordered[1:], strict=False)]
                if all(delta == 0 for delta in differences):
                    direction = "القيم ثابتة"
                elif all(delta >= 0 for delta in differences):
                    direction = "القيم غير متناقصة"
                elif all(delta <= 0 for delta in differences):
                    direction = "القيم غير متزايدة"
                else:
                    direction = "القيم متذبذبة"
                result.summary.append(description + f" {direction} عبر الفترات المعروضة.")
                # Calendar gaps are not zero-filled or called consecutive changes.
                ordinals = [dimension.ordinals[index] for index in dimension.order]
                if any(b - a != 1 for a, b in zip(ordinals, ordinals[1:], strict=False)):
                    warn(
                        "temporal_gaps",
                        "توجد فجوات بين الفترات؛ التغير بين الأطراف وليس معدلًا دوريًا.",
                    )
            elif compare:
                low, high = min(values), max(values)
                lows = [labels[i] for i, v in enumerate(values) if v == low]
                highs = [labels[i] for i, v in enumerate(values) if v == high]
                result.metrics.append(_metric(
                    measure, "group-gap", f"فرق الأعلى عن الأدنى — {measure.label}",
                    "difference", scope, high - low, unit=measure.unit,
                ))
                if high == low:
                    result.summary.append(f"• {measure.label}: جميع الفئات المسترجعة متساوية.")
                else:
                    result.summary.append(
                        f"• {measure.label}: الأعلى {decimal_text(high)} "
                        f"({', '.join(highs)})، الأدنى {decimal_text(low)} "
                        f"({', '.join(lows)})؛ الفرق {decimal_text(high - low)}."
                    )

            if share:
                if not measure.additive or not grouped_additive_query(
                    sql_query, dimension.column, measure.column
                ):
                    warn(
                        "share_denominator_unverified",
                        "لا يوجد تجميع إضافي موثوق بفئات منفصلة لتحديد مقام المساهمة.",
                    )
                    continue
                total = sum(values, Decimal(0))
                if any(value < 0 for value in values) or total <= 0:
                    warn(
                        "invalid_share_denominator",
                        "المساهمة غير معرفة لقيم سالبة أو مجموع يساوي صفرًا.",
                    )
                    continue
                share_scope = f"{scope}؛ المقام مجموع القيم المسترجعة ({decimal_text(total)})"
                for position, index in enumerate(dimension.order, start=1):
                    value = values[index]
                    result.metrics.append(_metric(
                        measure, f"share-{position}",
                        f"حصة {labels[index]} — {measure.label}",
                        "share", share_scope, value / total * 100, unit="%", derived=True,
                    ))
                result.summary.append(
                    f"• {measure.label}: حُسبت حصة كل فئة من مجموع القيم المسترجعة "
                    f"({decimal_text(total)})؛ وليست نسبة من إجمالي المؤسسة."
                )

    return result
