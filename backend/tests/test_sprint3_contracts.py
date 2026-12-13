"""Proposed AK-01 contract tests; no LLM or database calls are needed."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agents.contracts import AuthorizationContext, DatasetMeta, ViewGrant
from app.agents.state import AgentState
from app.core.events import FinalPayload, sse_event
from app.schemas.analytics import ChartPayload, MetricItem, OutlierItem
from app.schemas.chat import ChatResponse, ReportPayload
from app.services.onboarding.governance.identity import Principal

FIXTURE = Path(__file__).resolve().parents[2] / "evaluation/fixtures/sprint3_final.json"


def load_final() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_shared_rest_sse_fixture():
    raw = load_final()
    final = FinalPayload.model_validate(raw)
    rest_data = {key: value for key, value in raw.items() if key != "agents"}
    rest = ChatResponse(question="قارن الإيرادات", **rest_data)
    frame = sse_event("final", final)
    decoded = json.loads(frame.split("data: ", 1)[1])
    for key in (
        "table", "citations", "analysis", "report", "warnings", "result_status", "result_id"
    ):
        assert decoded[key] == rest.model_dump(mode="json")[key]
    assert decoded["analysis"]["metrics"][0]["value"] == "20"


def test_legacy_payloads_remain_valid():
    final = FinalPayload(conversation_id="old", answer="تم", route="supervisor")
    rest = ChatResponse(conversation_id="old", question="سؤال", answer="تم")
    assert final.result_status is rest.result_status is None
    assert final.analysis is rest.report is None
    assert final.warnings == rest.warnings == []
    assert final.citations == rest.citations == []


@pytest.mark.parametrize("value", [1.2, "NaN", "Infinity", "1,000", "1e3", None])
def test_computed_metric_rejects_invalid_decimal(value):
    raw = load_final()["analysis"]["metrics"][0]
    with pytest.raises(ValidationError):
        MetricItem.model_validate({**raw, "value": value})


def test_undefined_metric_is_not_zero():
    raw = load_final()["analysis"]["metrics"][0]
    metric = MetricItem.model_validate({**raw, "status": "undefined", "value": None})
    assert metric.value is None
    with pytest.raises(ValidationError):
        MetricItem.model_validate({**raw, "status": "undefined", "value": "0"})


@pytest.mark.parametrize("values", [[1], [1, float("nan")], [1, float("inf")],
                                    [True, 2], ["1", 2], [2**53, 2]])
def test_chart_rejects_invalid_values(values):
    raw = load_final()["analysis"]["charts"][0]
    raw["series"][0]["values"] = values
    with pytest.raises(ValidationError):
        ChartPayload.model_validate(raw)


def test_chart_types_and_limits():
    raw = load_final()["analysis"]["charts"][0]
    with pytest.raises(ValidationError):
        ChartPayload.model_validate({
            **raw, "type": "pie", "series": [{"name": "bad", "values": [0, -1]}],
        })
    with pytest.raises(ValidationError):
        ChartPayload.model_validate({
            **raw, "categories": ["a"] * 201,
            "series": [{"name": "too long", "values": [1] * 201}],
        })
    scatter = ChartPayload.model_validate({
        **raw, "type": "scatter", "categories": [],
        "series": [{"name": "valid", "points": [{"x": 1, "y": 2}]}],
    })
    assert scatter.series[0].points[0].y == 2
    with pytest.raises(ValidationError):
        ChartPayload.model_validate({**scatter.model_dump(), "categories": ["bad"]})


def test_report_and_partial_warning():
    raw = load_final()
    report = ReportPayload(
        title="الإيرادات", summary="ملخص", tables=[raw["table"]],
        metrics=raw["analysis"]["metrics"], charts=raw["analysis"]["charts"],
    )
    assert report.metrics[0].value == "20"
    with pytest.raises(ValidationError):
        FinalPayload.model_validate({**raw, "result_status": "partial"})
    final = FinalPayload.model_validate({
        **raw, "result_status": "partial", "report": report,
        "warnings": [{"code": "truncated_data", "message": "البيانات غير مكتملة"}],
    })
    assert final.report.title == "الإيرادات"


def test_outlier_bounds_and_dataset_metadata():
    raw = dict(
        metric_label="Revenue", observation_label="March", value="30",
        method="IQR", lower="0", upper="20", interpretation="Outside bounds",
    )
    assert OutlierItem(**raw).value == "30"
    with pytest.raises(ValidationError):
        OutlierItem(**{**raw, "value": "10"})
    with pytest.raises(ValidationError):
        DatasetMeta(
            source_id="s1", resource_ids=["v1"], columns=[], returned_rows=-1,
            coverage="unknown", scope_description="query",
        )


def test_explicit_empty_scope_and_blacklist():
    principal = Principal(
        user_id="u", tenant_id="tenant", roles=frozenset(), permissions=frozenset(),
        membership_id="m", session_id="s",
    )
    scope = AuthorizationContext(principal, (), frozenset(), frozenset())
    assert scope.views == () and scope.document_ids == frozenset()
    with pytest.raises(ValueError):
        ViewGrant("e", "s", "public", "v", "blacklist")
    with pytest.raises(ValueError):
        AuthorizationContext(principal, (), frozenset({"doc"}), frozenset())
    with pytest.raises(ValueError):
        AuthorizationContext(principal, (), None, frozenset())
    state: AgentState = {"authorization_context": scope}
    raw = load_final()
    final = FinalPayload.model_validate({**raw, **state})
    assert "authorization_context" not in final.model_dump()
