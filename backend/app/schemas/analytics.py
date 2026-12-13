"""Sprint 3 analytical output contracts (ADR-009 proposal)."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

ResultStatus = Literal["success", "empty", "partial", "clarification", "refused", "failed"]
Coverage = Literal["complete_for_query", "truncated", "unknown"]
MetricOperation = Literal[
    "count", "sum", "mean", "median", "min", "max", "stddev",
    "difference", "percent_change", "share", "other",
]
MetricStatus = Literal["computed", "undefined", "insufficient_data"]
ChartType = Literal["line", "bar", "pie", "scatter", "histogram"]

Text = Annotated[str, StringConstraints(strict=True, min_length=1, strip_whitespace=True)]
DecimalText = Annotated[
    str, StringConstraints(strict=True, pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")
]
MAX_CHART_POINTS = 200
MAX_CHART_SERIES = 10
MAX_SAFE_NUMBER = 2**53 - 1
ChartNumber = Annotated[
    float,
    Field(strict=True, allow_inf_nan=False, ge=-MAX_SAFE_NUMBER, le=MAX_SAFE_NUMBER),
]


class ContractModel(BaseModel):
    """New contracts reject unknown fields instead of silently dropping them."""

    model_config = ConfigDict(extra="forbid", strict=True)


class WarningItem(ContractModel):
    code: Text
    message: Text


class MetricComparison(ContractModel):
    previous_value: DecimalText | None = None
    current_value: DecimalText | None = None
    previous_label: Text
    current_label: Text


class MetricItem(ContractModel):
    id: Text
    label: Text
    value: DecimalText | None
    unit: Text | None = None
    operation: MetricOperation
    scope: Text
    status: MetricStatus
    comparison: MetricComparison | None = None

    @model_validator(mode="after")
    def validate_value(self) -> Self:
        if (self.status == "computed") != (self.value is not None):
            raise ValueError("Only computed metrics may carry a non-null value")
        return self


class ChartPoint(ContractModel):
    x: ChartNumber
    y: ChartNumber


class ChartSeries(ContractModel):
    name: Text
    values: list[ChartNumber | None] | None = Field(
        default=None, min_length=1, max_length=MAX_CHART_POINTS
    )
    points: list[ChartPoint] | None = Field(
        default=None, min_length=1, max_length=MAX_CHART_POINTS
    )

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if (self.values is None) == (self.points is None):
            raise ValueError("Provide exactly one of values or points")
        return self


class ChartPayload(ContractModel):
    id: Text
    type: ChartType
    title: Text
    x_label: Text | None = None
    y_label: Text | None = None
    unit: Text | None = None
    categories: list[Text] = Field(default_factory=list, max_length=MAX_CHART_POINTS)
    series: list[ChartSeries] = Field(min_length=1, max_length=MAX_CHART_SERIES)

    @model_validator(mode="after")
    def validate_chart(self) -> Self:
        if self.type == "scatter":
            if self.categories or any(series.points is None for series in self.series):
                raise ValueError("Scatter charts require points and no categories")
            return self
        if not self.categories:
            raise ValueError("A categorical chart requires categories")
        for series in self.series:
            if series.values is None or len(series.values) != len(self.categories):
                raise ValueError("Each series must align with categories")
        if self.type == "pie":
            values = self.series[0].values or []
            if (
                len(self.series) != 1
                or any(value is None or value < 0 for value in values)
                or not any(value is not None and value > 0 for value in values)
            ):
                raise ValueError("Pie charts require one non-negative series with a positive total")
        if self.type == "histogram":
            for series in self.series:
                if any(
                    value is None or value < 0 or not value.is_integer()
                    for value in series.values or []
                ):
                    raise ValueError("Histogram counts must be non-negative integers")
        return self


class OutlierItem(ContractModel):
    metric_label: Text
    observation_label: Text
    value: DecimalText
    method: Text
    lower: DecimalText
    upper: DecimalText
    interpretation: Text

    @model_validator(mode="after")
    def validate_bounds(self) -> Self:
        from decimal import Decimal

        lower, upper, value = map(Decimal, (self.lower, self.upper, self.value))
        if lower > upper or lower <= value <= upper:
            raise ValueError("Outlier must be outside ordered bounds")
        return self


def ensure_unique_ids(items: list[MetricItem] | list[ChartPayload]) -> None:
    ids = [item.id for item in items]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate metric or chart IDs")


class AnalysisPayload(ContractModel):
    summary: Text
    metrics: list[MetricItem] = Field(default_factory=list)
    charts: list[ChartPayload] = Field(default_factory=list)
    outliers: list[OutlierItem] = Field(default_factory=list)
    coverage: Coverage

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        ensure_unique_ids(self.metrics)
        ensure_unique_ids(self.charts)
        return self
