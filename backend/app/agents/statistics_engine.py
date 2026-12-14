"""Deterministic descriptive statistics for the rows actually returned by SQL.

No database/model calls, dynamic code, invented source IDs, or global estimates.
Decimal arithmetic keeps exact finite inputs; derived values are rounded to 28
significant digits (half even). All metrics state their returned-row scope.
"""

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any, Literal

import sqlglot
from sqlglot import exp

from app.agents.chart_engine import ChartMeasure, build_charts
from app.agents.comparison_engine import (
    MeasureSeries,
    compare_dataset,
    incompatible_units,
    is_dimension_column,
)
from app.agents.contracts import DatasetMeta
from app.agents.intent_rules import normalize_intent, outlier_requested
from app.agents.numeric_precision import decimal_text
from app.agents.outlier_engine import OutlierSeries, detect_outliers
from app.schemas.analytics import (
    AnalysisPayload,
    Coverage,
    MetricItem,
    MetricOperation,
    MetricStatus,
    ResultStatus,
    WarningItem,
)

MAX_ANALYSIS_ROWS = 10_000
MAX_ANALYSIS_COLUMNS = 64
MAX_MEASURES = 12
MAX_SUMMARY_MEASURES = 6
MAX_INPUT_DIGITS = 80
MAX_INPUT_EXPONENT = 100

AggregationMode = Literal["raw", "additive", "nonadditive", "unknown"]

_IDENTIFIER = re.compile(
    r"(?:^|_)(?:id|ids|uuid|code|key|phone|mobile|zip|postal|year|month|day|"
    r"rank|index|serial|batch|roll_number|account_number)(?:_|$)"
    r"|(?:^|_)(?:student|employee|customer|client|order|invoice|shipment|"
    r"account|document|product|tracking)_(?:number|no|num)(?:_|$)"
    r"|رقم\s*(?:الطالب|الموظف|العميل|القيد|الهاتف|الحساب|الطلب|الفاتورة|الشحنة)"
    r"|(?:^|\s)(?:معرف|معرّف|رمز|السنة|العام|الشهر|الدفعة)(?:\s|$)"
)
_NON_ADDITIVE = re.compile(
    r"(?:^|_)(?:avg|average|mean|median|rate|ratio|percent|percentage|pct|"
    r"margin|score|balance|price|unit_price|stddev|variance|distinct)(?:_|$)"
    r"|متوسط|وسيط|نسبة|نسبه|معدل|هامش|رصيد|سعر\s*الوحدة|انحراف|متميز"
    r"|%"
)
_ADDITIVE = re.compile(
    r"(?:^|_)(?:amount|quantity|qty|count|counts|students|employees|"
    r"sales|revenue|cost|expenses|outstanding|paid|total|sum|units)(?:_|$)"
    r"|(?:^|\s)(?:عدد|اجمالي|مجموع|كمية|مبلغ|ايرادات|مبيعات|تكلفة|"
    r"رسوم|متاخرات|مدفوعات)(?:\s|$)"
)
_COMPARE = re.compile(r"قارن|مقارن[هة]|فرق|فارق")
_DEFERRED = (
    (re.compile(r"ارتباط|علاقة\s+بين|correlation|انحدار"),
     "association_pending", "لم يُحسب الارتباط أو الانحدار في هذه المرحلة."),
    (re.compile(r"لماذا|السبب|اسباب|تنبؤ|توقع"),
     "inference_pending", "الإحصاء الوصفي لا يثبت السببية ولا يقدم تنبؤات."),
)


@dataclass(frozen=True, slots=True)
class StatisticalResult:
    analysis: AnalysisPayload | None
    warnings: list[WarningItem]
    status: ResultStatus


def _column_token(name: str) -> str:
    # Treat camelCase identifiers like studentId exactly like student_id.
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return normalize_intent(name).replace("-", "_")


def _numeric(value: object) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _decimal_value(value: object) -> Decimal | None:
    if not _numeric(value):
        return None
    # Bound arbitrary-size integers before converting them to decimal strings.
    if isinstance(value, int) and value.bit_length() > 340:
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        if not number.is_finite():
            return None
        representation = number.as_tuple()
        if (
            len(representation.digits) > MAX_INPUT_DIGITS
            or abs(representation.exponent) > MAX_INPUT_EXPONENT
            or (number and abs(number.adjusted()) > MAX_INPUT_EXPONENT)
        ):
            return None
        return number
    except (ArithmeticError, ValueError, TypeError):
        return None


def _sql_modes(sql: str) -> dict[str, AggregationMode]:
    """Recognize simple output expressions, not prove business additivity.

    Complex/nested SQL is intentionally unknown. AVG, division, distinct count
    and other aggregate expressions must not be summed or averaged unweighted.
    """
    if not sql.strip():
        return {}
    try:
        statements = sqlglot.parse(sql, read="postgres")
    except (ValueError, sqlglot.errors.SqlglotError):
        return {}
    if len(statements) != 1 or not isinstance(statements[0], exp.Select):
        return {}
    query = statements[0]
    if (
        query.find(exp.CTE, exp.Subquery, exp.Window, exp.Union)
        or sum(1 for _ in query.find_all(exp.Select)) != 1
    ):
        return {}
    modes: dict[str, AggregationMode] = {}
    for selection in query.selects:
        name = selection.alias_or_name
        if not name or name == "*":
            continue
        expression = selection.this if isinstance(selection, exp.Alias) else selection
        if isinstance(expression, exp.Column):
            mode: AggregationMode = "raw"
        elif (
            isinstance(expression, (exp.Sum, exp.Count))
            and not expression.find(exp.Distinct, exp.Div, exp.Window)
            and len(list(expression.find_all(exp.AggFunc))) == 1
        ):
            mode = "additive"
        elif isinstance(expression, exp.AggFunc) or expression.find(exp.AggFunc, exp.Div):
            mode = "nonadditive"
        else:
            mode = "unknown"
        # Duplicate aliases are not reliable provenance.
        modes[name] = mode if name not in modes else "unknown"
    return modes


def _metric(
    index: int, suffix: str, label: str, operation: MetricOperation,
    scope: str, value: Decimal | None, *, unit: str | None = None,
    derived: bool = False, status: MetricStatus = "computed",
) -> MetricItem:
    return MetricItem(
        id=f"measure-{index}-{suffix}", label=label,
        value=decimal_text(value, derived=derived) if value is not None else None,
        operation=operation, unit=unit, scope=scope, status=status,
    )


def _describe_values(
    values: list[Decimal], index: int, label: str, unit: str | None,
    scope: str, *, allow_mean: bool, allow_sum: bool,
) -> list[MetricItem]:
    """Compute distribution of observed values, not inferred population parameters."""
    if not values:
        return [
            _metric(
                index, "min", f"أدنى قيمة — {label}", "min", scope, None,
                unit=unit, status="insufficient_data",
            )
        ]
    ordered = sorted(values)
    count = len(ordered)
    with localcontext() as ctx:
        # Input bounds and row cap make this sufficient for exact sum, squares,
        # differences and median; only division/sqrt require approximation.
        ctx.prec = 512
        ctx.rounding = ROUND_HALF_EVEN
        total = sum(ordered, Decimal(0))
        middle = count // 2
        median = (
            ordered[middle] if count % 2
            else (ordered[middle - 1] + ordered[middle]) / Decimal(2)
        )
        low, high = ordered[0], ordered[-1]
        result = [
            _metric(index, "min", f"أدنى قيمة — {label}", "min", scope, low, unit=unit),
            _metric(index, "max", f"أعلى قيمة — {label}", "max", scope, high, unit=unit),
            _metric(index, "median", f"وسيط القيم — {label}", "median", scope,
                    median, unit=unit),
        ]
        if count >= 2:
            result.append(_metric(
                index, "range", f"مدى القيم (أعلى − أدنى) — {label}",
                "difference", scope, high - low, unit=unit,
            ))
        if allow_sum:
            result.append(_metric(
                index, "sum", f"مجموع القيم المسترجعة — {label}",
                "sum", scope, total, unit=unit,
            ))
        if allow_mean:
            mean = total / Decimal(count)
            # Population stddev over the observed values (ddof=0).
            variance = sum(((v - mean) ** 2 for v in ordered), Decimal(0)) / Decimal(count)
            result.extend([
                _metric(index, "mean", f"متوسط القيم المسترجعة — {label}",
                        "mean", scope, mean, unit=unit, derived=True),
                _metric(index, "stddev", f"الانحراف المعياري للقيم المسترجعة — {label}",
                        "stddev", scope, variance.sqrt(), unit=unit, derived=True),
            ])
        return result


def _coverage(metadata: DatasetMeta | None, rows_truncated: bool | None) -> Coverage:
    if rows_truncated is True or (metadata and metadata.coverage == "truncated"):
        return "truncated"
    if metadata is not None:
        return metadata.coverage
    # Existing SQL sentinel marks completeness for the query, not the institution.
    return "complete_for_query" if rows_truncated is False else "unknown"


def describe_dataset(
    rows: list[dict[str, Any]], *,
    question: str = "",
    metadata: DatasetMeta | dict | None = None,
    rows_truncated: bool | None = None,
    sql_query: str = "",
) -> StatisticalResult:
    warnings: list[WarningItem] = []

    def warn(code: str, message: str) -> None:
        if not any(w.code == code for w in warnings):
            warnings.append(WarningItem(code=code, message=message))

    if not rows:
        return StatisticalResult(None, [], "empty")

    n = len(rows)
    meta = None
    invalid_metadata = False
    if metadata is not None:
        try:
            meta = DatasetMeta.model_validate(metadata)
            if meta.returned_rows != n:
                raise ValueError("Metadata row count mismatch")
        except (ValueError, TypeError):
            invalid_metadata = True
            meta = None
            warn("metadata_mismatch", "بيانات وصف المصدر لا تتطابق مع الصفوف؛ أوقف الحساب.")

    coverage = "unknown" if invalid_metadata else _coverage(meta, rows_truncated)
    if rows_truncated is True:
        coverage = "truncated"
    scope = f"الصفوف المسترجعة من الاستعلام ({n} صف)"
    if meta is not None:
        scope += f"؛ {meta.scope_description[:250]}"
    if coverage == "truncated":
        warn("truncated_data", "تم الاقتصاص عند حد صفوف التنفيذ.")
    elif coverage == "unknown":
        warn("unknown_coverage", "اكتمال نطاق الاستعلام غير مؤكد؛ لا تعمم النتائج على المؤسسة.")

    metrics = [MetricItem(
        id="returned_rows", label="عدد الصفوف المسترجعة", value=str(n),
        operation="count", scope=scope, status="computed", unit="صف",
    )]

    # Refuse oversized/structurally invalid inputs instead of silently sampling.
    names = list(rows[0]) if isinstance(rows[0], dict) else []
    if (
        invalid_metadata or n > MAX_ANALYSIS_ROWS or len(names) > MAX_ANALYSIS_COLUMNS
        or not names or any(not isinstance(name, str) or not name.strip() for name in names)
    ):
        warn(
            "analysis_input_limit",
            "تعذر إجراء الحسابات التفصيلية ضمن حدود المحرك أو وصف البيانات.",
        )
        summary = f"أُعيد {n} صفًا، لكن تعذر التحقق من صلاحية البيانات للتحليل."
        return StatisticalResult(
            AnalysisPayload(summary=summary, metrics=metrics, coverage=coverage),
            warnings, "partial",
        )

    name_set = set(names)
    if any(not isinstance(row, dict) or not set(row) <= name_set for row in rows):
        warn("row_schema_mismatch", "بنية الصفوف غير متسقة؛ لم تُحسب مؤشرات من أعمدة متعارضة.")
        return StatisticalResult(
            AnalysisPayload(
                summary=f"أُعيد {n} صفًا ببنية غير متسقة.", metrics=metrics, coverage=coverage
            ),
            warnings, "partial",
        )
    columns = {col.name: col for col in meta.columns} if meta else {}
    if meta and set(columns) != name_set:
        warn("metadata_columns_mismatch", "أسماء الأعمدة لا تتطابق مع وصف البيانات؛ أوقف الحساب.")
        return StatisticalResult(
            AnalysisPayload(
                summary=f"أُعيد {n} صفًا دون وصف أعمدة متطابق.",
                metrics=metrics, coverage=coverage,
            ),
            warnings, "partial",
        )

    if incompatible_units(rows, meta):
        warn(
            "mixed_measure_units",
            "توجد وحدات أو عملات مختلفة أو غير محددة؛ حُجبت الحسابات العابرة للصفوف.",
        )
        return StatisticalResult(
            AnalysisPayload(
                summary=f"أُعيد {n} صفًا بوحدات غير متجانسة؛ لم تُجمع أو تُقارن قيمها.",
                metrics=metrics, coverage=coverage,
            ),
            warnings, "partial",
        )

    sql_modes = _sql_modes(sql_query)
    normalized_question = normalize_intent(question)
    comparison_requested = bool(_COMPARE.search(normalized_question))
    parts: list[str] = []
    series: list[MeasureSeries] = []
    outlier_series: list[OutlierSeries] = []
    chart_measures: list[ChartMeasure] = []
    wants_outliers = outlier_requested(question)
    processed = 0
    for index, name in enumerate(names, start=1):
        column = columns.get(name)
        label = (column.label if column else name).strip()[:150]
        unit = column.unit if column else None
        token = _column_token(name)
        label_token = _column_token(label)
        if (
            _IDENTIFIER.search(token) or _IDENTIFIER.search(label_token)
            or is_dimension_column(name, label)
        ):
            continue
        if column and column.kind not in ("number", "decimal", "unknown"):
            continue
        raw_values = [row.get(name) for row in rows]
        declared_numeric = bool(column and column.kind in ("number", "decimal"))
        if not declared_numeric and not any(_numeric(v) for v in raw_values):
            continue
        if processed >= MAX_MEASURES:
            warn("measure_limit", f"حُللت أول {MAX_MEASURES} أعمدة رقمية صالحة فقط.")
            break
        processed += 1

        # A mixed text/numeric inferred column is ambiguous. Do not cherry-pick
        # numeric-looking strings or coerce identifiers, booleans, dates, or codes.
        if not declared_numeric and any(v is not None and not _numeric(v) for v in raw_values):
            warn("mixed_column", f"استُبعد العمود {label} لاختلاط أنواع قيمه.")
            continue

        values: list[Decimal] = []
        observations: list[tuple[int, Decimal]] = []
        chart_values: list[Decimal | None] = []
        missing = invalid = 0
        for row_number, raw in enumerate(raw_values, start=1):
            if raw is None:
                missing += 1
                chart_values.append(None)
                continue
            value = _decimal_value(raw)
            chart_values.append(value)
            if value is None:
                invalid += 1
            else:
                values.append(value)
                if wants_outliers:
                    observations.append((row_number, value))
        valid = len(values)
        measure_scope = f"{scope}؛ {valid} قيمة صالحة من {n} في {label}"
        for suffix, title, count in (
            ("valid", "القيم الرقمية الصالحة", valid),
            ("missing", "القيم المفقودة", missing),
            ("invalid", "القيم غير الصالحة", invalid),
        ):
            metrics.append(_metric(
                index, suffix, f"{title} — {label}", "count", scope,
                Decimal(count), unit="قيمة",
            ))
        if missing:
            warn("missing_values", "استُبعدت القيم المفقودة من حسابات الأعمدة ولم تُستبدل بصفر.")
        if invalid:
            warn("invalid_numeric_values", "استُبعدت القيم غير الصالحة أو خارج حدود الدقة.")

        mode = sql_modes.get(name, "unknown")
        if mode == "unknown" and not sql_query and meta and meta.is_aggregated is False:
            mode = "raw"
        if mode == "raw" and meta and meta.is_aggregated is True:
            # A column projected from a preaggregated view can hide AVG/ratios.
            mode = "unknown"
        nonadditive = bool(
            mode == "nonadditive"
            or _NON_ADDITIVE.search(token)
            or _NON_ADDITIVE.search(label_token)
            or (unit and ("%" in unit or "٪" in unit))
        )
        allow_mean = mode in ("raw", "additive") and not nonadditive
        # Only sum demonstrably additive-looking quantities or direct COUNT/SUM
        # outputs, and label this as arithmetic over returned rows.
        allow_sum = allow_mean and (
            mode == "additive" or bool(
                _ADDITIVE.search(token) or _ADDITIVE.search(label_token)
            )
        )
        if nonadditive and valid:
            warn(
                "nonadditive_measure",
                "لم تُجمع النسب أو المتوسطات أو المقاييس غير القابلة للجمع.",
            )
        elif mode == "unknown" and valid:
            warn(
                "unknown_measure_semantics",
                "حُجب الجمع والمتوسط لبعض الأعمدة لغياب وصف تجميع موثوق.",
            )
        if not valid:
            warn("insufficient_numeric_values", "بعض الأعمدة لا تحتوي على قيم رقمية صالحة.")
        if comparison_requested and valid < 2:
            warn("comparison_insufficient_data", "المقارنة تحتاج قيمتين صالحتين على الأقل.")

        computed = _describe_values(
            values, index, label, unit, measure_scope,
            allow_mean=allow_mean, allow_sum=allow_sum,
        )
        metrics.extend(computed)
        if allow_mean:
            series.append(MeasureSeries(
                index=index, column=name, label=label, unit=unit,
                values=tuple(values) if valid == n else (),
                additive=mode == "additive" and allow_sum,
            ))
        if mode != "unknown" and valid:
            chart_measures.append(ChartMeasure(
                index=index, column=name, label=label, unit=unit,
                values=tuple(chart_values), additive=mode == "additive" and allow_sum,
            ))
        if wants_outliers:
            outlier_series.append(OutlierSeries(
                index=index, label=label, unit=unit, observations=tuple(observations),
                comparable=allow_mean, scope=measure_scope,
            ))
        if valid and len(parts) < MAX_SUMMARY_MEASURES:
            lookup = {m.operation: m.value for m in computed}
            details = [
                f"الأدنى {lookup['min']}", f"الأعلى {lookup['max']}",
                f"الوسيط {lookup['median']}",
            ]
            if lookup.get("sum") is not None:
                details.append(f"مجموع القيم {lookup['sum']}")
            if lookup.get("mean") is not None:
                details.append(f"المتوسط {lookup['mean']}")
            if comparison_requested and lookup.get("difference") is not None:
                details.append(f"المدى {lookup['difference']}")
            parts.append(f"• {label} ({valid} قيمة صالحة): " + "، ".join(details) + ".")

    if not any(m.operation in ("min", "max") and m.status == "computed" for m in metrics):
        warn("no_numeric_measures", "لا توجد قياسات رقمية صالحة للتحليل في الصفوف المسترجعة.")

    comparisons = compare_dataset(
        rows, series, question=question, metadata=meta,
        coverage=coverage, sql_query=sql_query,
    )
    metrics.extend(comparisons.metrics)
    for warning in comparisons.warnings:
        warn(warning.code, warning.message)

    outlier_result = detect_outliers(outlier_series, coverage) if wants_outliers else None
    if outlier_result is not None:
        metrics.extend(outlier_result.metrics)
        for warning in outlier_result.warnings:
            warn(warning.code, warning.message)

    chart_result = build_charts(
        rows, chart_measures, question=question, metadata=meta,
        coverage=coverage, sql_query=sql_query,
    )
    for warning in chart_result.warnings:
        warn(warning.code, warning.message)

    for pattern, code, message in _DEFERRED:
        if pattern.search(normalized_question):
            warn(code, message)

    header = f"التحليل الإحصائي الوصفي لعدد {n} صفًا مسترجعًا (لا يمثل إجمالي المؤسسة)."
    if parts:
        summary = header + "\n" + "\n".join(parts)
        if processed > MAX_SUMMARY_MEASURES:
            summary += "\nتوجد تفاصيل إضافية في المؤشرات المنظمة."
    else:
        summary = header + "\nلم تتوفر قياسات رقمية يمكن تحليلها."
    if comparisons.summary:
        summary += "\n" + "\n".join(comparisons.summary)
    if outlier_result is not None and outlier_result.summary:
        summary += "\n" + "\n".join(outlier_result.summary)
    if chart_result.summary:
        summary += "\n" + "\n".join(chart_result.summary)
    if coverage != "complete_for_query":
        summary += "\nالنتائج مقصورة على الصفوف المتاحة ولا يجوز تعميمها."
    if warnings:
        summary += "\nتنبيه: " + " ".join(w.message for w in warnings)
    return StatisticalResult(
        AnalysisPayload(
            summary=summary, metrics=metrics, coverage=coverage,
            charts=chart_result.charts,
            outliers=outlier_result.outliers if outlier_result is not None else [],
        ),
        warnings, "partial" if warnings else "success",
    )
