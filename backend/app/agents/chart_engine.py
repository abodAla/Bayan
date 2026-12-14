"""Build typed, data-only chart payloads from validated returned SQL rows.

No model calls, JavaScript, HTML, arbitrary chart configuration or implicit
aggregation. Exact Decimal metrics remain authoritative; chart coordinates
are display numbers in the bounded JSON contract.
"""

import math
import re
import unicodedata
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

from app.agents.comparison_engine import (
    Dimension,
    grouped_additive_query,
    other_dimensions_vary,
    resolve_dimension,
)
from app.agents.contracts import DatasetMeta
from app.agents.intent_rules import chart_preferences, chart_requested, normalize_intent
from app.agents.numeric_precision import decimal_text
from app.schemas.analytics import (
    MAX_CHART_POINTS,
    MAX_SAFE_NUMBER,
    ChartPayload,
    ChartPoint,
    ChartSeries,
    ChartType,
    Coverage,
    WarningItem,
)

MAX_CHARTS = 4
MAX_HISTOGRAM_BINS = 16
MAX_PIE_CATEGORIES = 12
MAX_LABEL_LENGTH = 150
_TEMPORAL = re.compile(r"اتجاه|تطور|نمو|تغير|trend|growth")
_GROUP = re.compile(r"قارن|مقارن[هة]|فرق|فارق")
_SHARE = re.compile(
    r"نسبة\s+مساهمة|حصة\s+كل|نسبة\s+كل[^؟?؛.]{0,80}من\s+(?:اجمالي|مجموع)|share of"
)


@dataclass(frozen=True, slots=True)
class ChartMeasure:
    index: int
    column: str
    label: str
    unit: str | None
    values: tuple[Decimal | None, ...]
    additive: bool


@dataclass(frozen=True, slots=True)
class ChartResult:
    charts: list[ChartPayload]
    warnings: list[WarningItem]
    summary: list[str]


def _display_value(value: Decimal) -> float:
    """Do not silently clip, overflow, underflow, or collapse significant digits."""
    if not value.is_finite() or value.copy_abs() > MAX_SAFE_NUMBER:
        raise ValueError("Value exceeds chart number domain")
    number = float(value)
    if not math.isfinite(number) or Decimal(str(number)) != value:
        raise ValueError("Value loses precision in chart representation")
    return number


def _axis(measure: ChartMeasure) -> str:
    return f"{measure.label} ({measure.unit})" if measure.unit else measure.label


def _safe_text(text: str) -> bool:
    # Actual UI must still escape all text, including SQL-derived axis titles.
    return bool(
        text.strip() and len(text) <= MAX_LABEL_LENGTH
        and "<" not in text and ">" not in text
        and not any(unicodedata.category(char).startswith("C") for char in text)
    )


def _safe_dimension(dimension: Dimension) -> bool:
    return _safe_text(dimension.column) and all(_safe_text(label) for label in dimension.labels)


def _histogram(measure: ChartMeasure) -> ChartPayload | None:
    values = [value for value in measure.values if value is not None]
    if len(values) < 2:
        return None
    low, high = min(values), max(values)
    with localcontext() as ctx:
        ctx.prec = 512
        ctx.rounding = ROUND_HALF_EVEN
        if low == high:
            labels = [decimal_text(low)]
            counts = [len(values)]
        else:
            # Power-of-two bin counts give exact terminating decimal boundaries.
            bins = 2
            while bins < MAX_HISTOGRAM_BINS and bins * bins < len(values):
                bins *= 2
            width = (high - low) / bins
            edges = [low + width * i for i in range(bins + 1)]
            counts = [0] * bins
            for value in values:
                # Use exact boundary comparisons, not floating bucket indices.
                index = next(
                    (i for i in range(bins - 1) if value < edges[i + 1]), bins - 1
                )
                counts[index] += 1
            labels = [
                f"[{decimal_text(edges[i])}, {decimal_text(edges[i + 1])}"
                + ("]" if i == bins - 1 else ")")
                for i in range(bins)
            ]
    if any(len(label) > MAX_LABEL_LENGTH for label in labels):
        raise ValueError("Histogram labels exceed the display budget")
    return ChartPayload(
        id=f"chart-{measure.index}-histogram", type="histogram",
        title=f"التوزيع التكراري للقيم المسترجعة — {measure.label}",
        x_label=_axis(measure), y_label="عدد القيم", unit="قيمة", categories=labels,
        series=[ChartSeries(name="التكرار", values=[float(count) for count in counts])],
    )


def _scatter(measures: list[ChartMeasure]) -> ChartPayload | None:
    if len(measures) != 2:
        return None
    x, y = measures
    if len(x.values) != len(y.values):
        return None
    pairs = [
        (a, b) for a, b in zip(x.values, y.values, strict=True)
        if a is not None and b is not None
    ]
    if not 2 <= len(pairs) <= MAX_CHART_POINTS:
        return None
    return ChartPayload(
        id=f"chart-{x.index}-{y.index}-scatter", type="scatter",
        title=f"تشتت القيم المسترجعة — {x.label} / {y.label}",
        x_label=_axis(x), y_label=_axis(y),
        series=[ChartSeries(
            name="الأزواج المسترجعة",
            points=[ChartPoint(x=_display_value(a), y=_display_value(b)) for a, b in pairs],
        )],
    )


def _categorical(
    measure: ChartMeasure, dimension: Dimension, kind: ChartType, *,
    sql_query: str, coverage: Coverage,
) -> ChartPayload | None:
    count = len(dimension.order)
    if not 2 <= count <= MAX_CHART_POINTS or len(measure.values) != count:
        return None
    if not _safe_dimension(dimension):
        return None
    values = [measure.values[index] for index in dimension.order]
    if not any(value is not None for value in values):
        return None
    if kind == "pie":
        if (
            coverage != "complete_for_query"
            or count > MAX_PIE_CATEGORIES
            or not measure.additive
            or not grouped_additive_query(sql_query, dimension.column, measure.column)
            or any(value is None or value < 0 for value in values)
            or not any(value is not None and value > 0 for value in values)
        ):
            return None
    labels = [dimension.labels[index] for index in dimension.order]
    return ChartPayload(
        id=f"chart-{measure.index}-{kind}", type=kind,
        title=(
            f"مساهمة الفئات من مجموع القيم المسترجعة — {measure.label}"
            if kind == "pie" else f"القيم المسترجعة حسب {dimension.column} — {measure.label}"
        ),
        x_label=dimension.column, y_label=_axis(measure), unit=measure.unit,
        categories=labels,
        series=[ChartSeries(
            name=measure.label,
            values=[_display_value(value) if value is not None else None for value in values],
        )],
    )


def build_charts(
    rows: list[dict[str, Any]], measures: list[ChartMeasure], *,
    question: str, metadata: DatasetMeta | None, coverage: Coverage, sql_query: str,
) -> ChartResult:
    """Choose only supported chart types; optional charts never degrade core results."""
    result = ChartResult([], [], [])
    explicit = chart_requested(question)
    preferences = chart_preferences(question)
    normalized = normalize_intent(question)
    temporal_request = bool(_TEMPORAL.search(normalized))
    share_request = bool(_SHARE.search(normalized))
    group_request = bool(_GROUP.search(normalized))
    if not (explicit or temporal_request or share_request or group_request):
        return result

    def warn(code: str, message: str) -> None:
        if explicit and not any(item.code == code for item in result.warnings):
            result.warnings.append(WarningItem(code=code, message=message))

    # Do not replace an invalid scatter axis with another measure or silently
    # alter axis/category text. The frontend must also use escaped text nodes.
    if any(not _safe_text(_axis(measure)) for measure in measures):
        warn("chart_unsafe_labels", "توجد تسميات محاور غير صالحة؛ لم يُنشأ الرسم.")
        return result
    if not measures:
        warn("chart_no_measures", "لا توجد مقاييس رقمية موثوقة لإنتاج رسم بياني.")
        return result
    if len(preferences) > 1:
        warn("chart_type_ambiguous", "حدد نوعًا واحدًا من الرسوم المطلوبة؛ لم يُختر نوع عشوائي.")
        return result

    # A chart of actual returned rows may be drawn even if coverage is unknown,
    # except pie (requires a verified denominator). The title states the scope.
    temporal = resolve_dimension(rows, metadata, True)
    categorical = resolve_dimension(rows, metadata, False)
    if temporal and other_dimensions_vary(rows, temporal, {m.column for m in measures}):
        temporal = None
    if categorical and other_dimensions_vary(rows, categorical, {m.column for m in measures}):
        categorical = None
    kind = preferences[0] if preferences else None
    dimension = None

    if kind == "line":
        dimension = temporal
    elif kind == "bar" or kind == "pie":
        dimension = categorical or temporal
    elif kind is None:
        if share_request:
            kind, dimension = "pie", categorical or temporal
        elif temporal and (temporal_request or not categorical):
            kind, dimension = "line", temporal
        elif categorical:
            kind, dimension = "bar", categorical
        elif explicit and not (temporal_request or group_request):
            # Generic chart of measurements with no verified category/time axis.
            kind = "histogram"
        else:
            warn("chart_dimension_missing", "لا يوجد محور زمني أو فئوي موثوق للرسم.")
            return result

    if kind in ("line", "bar", "pie") and dimension is None:
        warn("chart_dimension_missing", "لا يوجد محور فئوي أو زمني موثوق للنوع المطلوب.")
        return result
    if kind == "line" and dimension is not None:
        ordinals = [dimension.ordinals[index] for index in dimension.order]
        if any(b - a != 1 for a, b in zip(ordinals, ordinals[1:], strict=False)):
            if preferences:
                warn("chart_temporal_gaps", "الفترات غير متصلة؛ لم يُرسم خط بفواصل زمنية مضللة.")
                return result
            # A chronological bar chart does not imply uniform time intervals.
            kind = "bar"
            result.summary.append("استُخدمت أعمدة مرتبة زمنيًا بدل وصل فترات غير متصلة.")
    if kind in ("line", "bar", "pie") and len(rows) > MAX_CHART_POINTS:
        warn("chart_point_limit", "تجاوز عدد النقاط 200؛ لم تُقتطع أو تُجمع تلقائيًا.")
        return result
    if kind == "scatter":
        try:
            chart = _scatter(measures)
        except ValueError:
            warn("chart_number_unsafe", "تعذر تمثيل الأرقام في الرسم دون فقد دقة معتبرة.")
            return result
        if chart is None:
            warn(
                "chart_scatter_requirements",
                "يلزم مقياسان رقميان وأزواج صالحة من صفين إلى 200 صف للرسم المبعثر.",
            )
            return result
        result.charts.append(chart)
        if len(chart.series[0].points or []) != len(rows):
            warn("chart_missing_pairs", "استُبعدت الأزواج ذات القيمة المفقودة من الرسم.")
    else:
        if len(measures) > MAX_CHARTS:
            warn("chart_limit", "أُنتجت رسوم لأول أربعة مقاييس مؤهلة فقط.")
        for measure in measures[:MAX_CHARTS]:
            try:
                if kind == "histogram":
                    chart = _histogram(measure)
                elif dimension is not None and kind in ("line", "bar", "pie"):
                    chart = _categorical(
                        measure, dimension, kind, sql_query=sql_query, coverage=coverage,
                    )
                else:
                    chart = None
            except ValueError:
                warn("chart_number_unsafe", "تعذر تمثيل بعض القيم دون فقد دقة معتبرة.")
                continue
            if chart is None:
                warn(
                    "chart_requirements_unmet",
                    "بعض المقاييس لا تستوفي شروط الرسم المطلوب؛ لم تُختلق بيانات بديلة.",
                )
            else:
                result.charts.append(chart)

    if result.charts:
        result.summary.append(
            f"أُنشئت {len(result.charts)} حمولة رسم من القيم المسترجعة؛ "
            "المؤشرات العشرية المنظمة هي المرجع العددي الدقيق."
        )
    elif explicit:
        warn("chart_unavailable", "لم تتوفر بيانات مناسبة لإنشاء الرسم المطلوب.")
    return result
