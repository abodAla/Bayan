"""Univariate IQR screening over actual SQL observations, not fraud detection.

Quartiles use linear interpolation (Hyndman-Fan type 7). The 1.5-IQR fences
flag only strictly outside observations. We require eight valid observations
as a conservative project policy; it is not a guarantee of statistical power.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from app.agents.numeric_precision import decimal_text
from app.schemas.analytics import (
    Coverage,
    MetricItem,
    MetricOperation,
    MetricStatus,
    OutlierItem,
    WarningItem,
)

MIN_OBSERVATIONS = 8
MAX_OUTLIER_DETAILS = 50
FENCE_MULTIPLIER = Decimal("1.5")
METHOD = "IQR 1.5 (linear quartiles, type 7)"


@dataclass(frozen=True, slots=True)
class OutlierSeries:
    index: int
    label: str
    unit: str | None
    observations: tuple[tuple[int, Decimal], ...]  # 1-based original row position
    comparable: bool
    scope: str


@dataclass(frozen=True, slots=True)
class OutlierResult:
    metrics: list[MetricItem]
    outliers: list[OutlierItem]
    warnings: list[WarningItem]
    summary: list[str]


def _quartile(ordered: list[Decimal], numerator: int) -> Decimal:
    """Evaluate p=numerator/4 at h=(n-1)p, using exact bounded decimals."""
    index, fraction = divmod((len(ordered) - 1) * numerator, 4)
    if not fraction:
        return ordered[index]
    return ordered[index] + (ordered[index + 1] - ordered[index]) * Decimal(fraction) / 4


def _metric(
    measure: OutlierSeries, suffix: str, label: str, operation: MetricOperation,
    value: Decimal | None, *, unit: str | None = None,
    status: MetricStatus = "computed",
) -> MetricItem:
    return MetricItem(
        id=f"iqr-{measure.index}-{suffix}", label=f"{label} — {measure.label}",
        value=decimal_text(value) if value is not None else None,
        operation=operation, unit=unit, scope=measure.scope, status=status,
    )


def detect_outliers(series: list[OutlierSeries], coverage: Coverage) -> OutlierResult:
    """Screen comparable, already validated numeric series; no imputation or LLM.

    Inputs come from the bounded statistics engine, not the request body.
    The result is a description of the returned observations, never a diagnosis,
    allegation or institution-wide threshold.
    """
    result = OutlierResult([], [], [], [])

    def warn(code: str, message: str) -> None:
        if not any(item.code == code for item in result.warnings):
            result.warnings.append(WarningItem(code=code, message=message))

    if coverage != "complete_for_query":
        warn(
            "outlier_incomplete_coverage",
            "تغطية الاستعلام غير مؤكدة أو مقتطعة؛ لم يُجرَ كشف الشذوذ لتجنب تحيز العينة.",
        )
        return result
    if not series:
        warn("outlier_no_measures", "لا توجد قياسات رقمية مؤهلة لكشف القيم الشاذة.")
        return result

    evaluated = 0
    total_flags = 0
    for measure in series:
        observations = measure.observations
        n = len(observations)
        if not measure.comparable:
            warn(
                "outlier_measure_unverified",
                "استُبعدت مقاييس ذات دلالة أو تجميع غير موثوق من كشف الشذوذ.",
            )
            result.metrics.append(_metric(
                measure, "count", "عدد القيم الشاذة", "count", None,
                unit="قيمة", status="undefined",
            ))
            continue
        if n < MIN_OBSERVATIONS:
            warn(
                "outlier_insufficient_sample",
                f"يتطلب كشف IQR ثماني قيم صالحة على الأقل ({MIN_OBSERVATIONS}).",
            )
            result.metrics.append(_metric(
                measure, "count", "عدد القيم الشاذة", "count", None,
                unit="قيمة", status="insufficient_data",
            ))
            continue

        values = sorted(value for _, value in observations)
        with localcontext() as ctx:
            ctx.prec = 512
            ctx.rounding = ROUND_HALF_EVEN
            q1, q3 = _quartile(values, 1), _quartile(values, 3)
            iqr = q3 - q1
            for suffix, label, value in (
                ("q1", "الربيع الأول Q1", q1),
                ("q3", "الربيع الثالث Q3", q3),
                ("width", "المدى الربيعي IQR", iqr),
            ):
                result.metrics.append(_metric(
                    measure, suffix, label, "other", value, unit=measure.unit,
                ))

            # A degenerate IQR with a nonconstant series would classify every
            # differing value as an anomaly. Treat that case as inconclusive.
            if iqr == 0 and values[0] != values[-1]:
                warn(
                    "outlier_degenerate_iqr",
                    "المدى الربيعي صفر رغم اختلاف القيم؛ النتيجة غير حاسمة ولا تُختلق حدود بديلة.",
                )
                result.metrics.append(_metric(
                    measure, "count", "عدد القيم الشاذة", "count", None,
                    unit="قيمة", status="undefined",
                ))
                continue

            lower = q1 - FENCE_MULTIPLIER * iqr
            upper = q3 + FENCE_MULTIPLIER * iqr
            flags = [
                (row, value) for row, value in observations
                if value < lower or value > upper
            ]
            evaluated += 1
            total_flags += len(flags)
            result.metrics.extend([
                _metric(measure, "lower", "حد IQR الأدنى", "other", lower, unit=measure.unit),
                _metric(measure, "upper", "حد IQR الأعلى", "other", upper, unit=measure.unit),
                _metric(measure, "count", "عدد القيم الشاذة", "count",
                        Decimal(len(flags)), unit="قيمة"),
            ])
            result.summary.append(
                f"• {measure.label}: فُحصت {n} قيمة صالحة؛ "
                f"Q1 = {decimal_text(q1)}، Q3 = {decimal_text(q3)}، "
                f"الحدان {decimal_text(lower)} و{decimal_text(upper)}؛ "
                f"عدد القيم خارج الحدود {len(flags)}."
            )
            # Preserve the original SQL row position, without copying names,
            # identifiers or other personal information into the observation label.
            remaining = MAX_OUTLIER_DETAILS - len(result.outliers)
            for row, value in flags[:remaining]:
                direction = "أدنى من الحد الأدنى" if value < lower else "أعلى من الحد الأعلى"
                result.outliers.append(OutlierItem(
                    metric_label=measure.label,
                    observation_label=f"صف النتيجة رقم {row}",
                    value=decimal_text(value),
                    method=METHOD,
                    lower=decimal_text(lower),
                    upper=decimal_text(upper),
                    interpretation=(
                        f"{direction} وفق IQR في القيم المحللة؛ مؤشر للمراجعة فقط."
                    ),
                ))

    if total_flags > len(result.outliers):
        warn(
            "outlier_details_limited",
            f"حُسبت كل الحالات ({total_flags})؛ عُرض أول {MAX_OUTLIER_DETAILS} تفصيلًا فقط.",
        )
    if evaluated:
        result.summary.insert(
            0, "كشف القيم الشاذة: طريقة IQR بحدود 1.5 من المدى الربيعي."
        )
        result.summary.append(
            "الفحص أحادي المتغير ومقصور على الصفوف المسترجعة؛ "
            "القيمة الشاذة إحصائيًا لا تثبت خطأً أو احتيالًا أو مخالفة."
        )
        if not total_flags:
            result.summary.append("لم تظهر قيم خارج الحدود في المقاييس التي أمكن فحصها.")
    else:
        result.summary.append("لم تتوفر شروط كافية لإجراء كشف IQR صالح.")
    return result
