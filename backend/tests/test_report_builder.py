"""Structured reports preserve evidence, scope, precision and transport parity."""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.agents import graph, reporter_agent, supervisor
from app.agents.report_builder import build_structured_report
from app.agents.result_projection import project_chat_result
from app.agents.statistics_engine import describe_dataset
from app.schemas.analytics import WarningItem
from app.schemas.chat import ReportPayload

SQL_DONE = {"agent": "sql_agent", "status": "done"}
RAG_DONE = {"agent": "rag_agent", "status": "done"}
ANALYST_DONE = {"agent": "analyst_agent", "status": "done"}
CITATION = {
    "doc_id": "test-doc", "doc_title": "لائحة تجريبية", "section": "4",
    "page": 2, "excerpt": "الحد الأعلى 25% من الساعات.",
}


def _sql_state(rows, **extra):
    return {
        "question": "تقرير عن المبالغ", "intent": "report", "output_format": "chat",
        "route": "sql_agent", "route_plan": ["sql_agent", "reporter_agent"],
        "query_results": rows, "rows_truncated": False,
        "agent_trace": [SQL_DONE], **extra,
    }


def _codes(built):
    return {warning.code for warning in built.new_warnings}


def test_sql_report_exact_cells_and_no_invented_id():
    built = build_structured_report(_sql_state([
        {"amount": Decimal("9007199254740993.123456789"), "count": 9007199254740993},
        {"amount": Decimal("0.01"), "count": 2},
    ]))
    assert built.status == "success"
    report = built.report
    assert report.report_id is None and report.period is None
    assert report.tables[0].rows == [
        ["9007199254740993.123456789", "9007199254740993"], ["0.01", 2],
    ]
    assert report.metrics == [] and report.charts == [] and report.citations == []
    assert "2 صفًا" in report.summary
    assert "لا إجمالي المؤسسة" in report.sections[1].text


def test_analysis_and_charts_are_copied_without_recalculation():
    rows = [
        {"branch": "أ", "amount": Decimal("0.1")},
        {"branch": "ب", "amount": Decimal("0.2")},
    ]
    stats = describe_dataset(
        rows, question="قارن المبالغ", sql_query="SELECT branch, amount FROM v",
        rows_truncated=False,
    )
    built = build_structured_report(_sql_state(
        rows, analysis=stats.analysis, agent_trace=[SQL_DONE, ANALYST_DONE],
        route_plan=["sql_agent", "analyst_agent", "reporter_agent"],
    ))
    assert built.status == "success"
    assert built.report.metrics == stats.analysis.metrics
    assert built.report.charts == stats.analysis.charts
    assert built.report.charts
    assert "0.3" in built.answer


def test_outliers_are_preserved_in_report_section():
    rows = [{"amount": i} for i in [1, 2, 3, 4, 5, 6, 7, 100]]
    stats = describe_dataset(
        rows, question="اكتشف القيم الشاذة", sql_query="SELECT amount FROM v",
        rows_truncated=False,
    )
    built = build_structured_report(_sql_state(
        rows, analysis=stats.analysis, agent_trace=[SQL_DONE, ANALYST_DONE],
        route_plan=["sql_agent", "analyst_agent", "reporter_agent"],
    ))
    section = next(s for s in built.report.sections if s.title == "القيم الشاذة")
    assert "100" in section.text and "-2.5" in section.text and "11.5" in section.text
    assert "ليست إثباتًا" in section.text


def test_rag_report_uses_citations_not_model_claims():
    built = build_structured_report({
        "question": "تقرير عن لائحة الإجازات",
        "route": "rag_agent", "route_plan": ["rag_agent", "reporter_agent"],
        "agent_trace": [RAG_DONE], "citations": [CITATION],
        "answer": "UNSUPPORTED_MODEL_CLAIM",
    })
    assert built.status == "success"
    assert built.report.citations[0].doc_id == "test-doc"
    assert built.report.tables == []
    assert built.report.metrics == []
    assert CITATION["excerpt"] in built.report.model_dump_json()
    assert "UNSUPPORTED_MODEL_CLAIM" not in built.report.model_dump_json()


def test_hybrid_missing_sql_returns_reference_only_partial_report():
    built = build_structured_report({
        "question": "تقرير عن المخالفين حسب اللائحة",
        "route_plan": ["rag_agent", "sql_agent", "reporter_agent"],
        "agent_trace": [RAG_DONE], "citations": [CITATION],
    })
    assert built.status == "partial"
    assert built.report.citations and not built.report.tables
    assert "missing_policy_evidence" in _codes(built)
    assert "لا يثبت تطبيق المعيار" in built.answer


def test_export_request_preserves_report_without_claiming_file():
    built = build_structured_report(_sql_state([{"amount": 10}], output_format="pdf"))
    assert built.report is not None
    assert built.report.report_id is None
    assert built.status == "partial"
    assert "report_export_pending" in _codes(built)
    assert "لم يُنشأ ملف تنزيل" in built.answer


@pytest.mark.parametrize("error", [None, "db_unavailable"])
def test_no_data_does_not_create_fictitious_report(error):
    built = build_structured_report(_sql_state([], **({"error": error} if error else {})))
    assert built.report is None
    assert built.status == ("failed" if error else "empty")


def test_refused_or_scoped_state_cannot_create_report():
    for extra in ({"result_status": "refused"}, {"authorization_context": object()}):
        built = build_structured_report(_sql_state([{"amount": 10}], **extra))
        assert built.report is None and built.status == "refused"


def test_terminal_failure_cannot_republish_stale_references():
    built = build_structured_report({
        "result_status": "failed", "citations": [CITATION],
        "agent_trace": [{"agent": "rag_agent", "status": "failed"}],
    })
    assert built.report is None and built.status == "failed"


def test_partial_rag_failure_preserves_only_available_reference_evidence():
    built = build_structured_report({
        "result_status": "partial", "citations": [CITATION],
        "agent_trace": [{"agent": "rag_agent", "status": "failed"}],
        "error": "agent_execution_failed",
    })
    assert built.report is not None and built.status == "partial"
    assert built.report.citations[0].doc_id == "test-doc"
    assert "report_upstream_failure" in _codes(built)


def test_hybrid_report_requires_reference_evidence():
    built = build_structured_report(_sql_state(
        [{"amount": 10}], route_plan=["rag_agent", "sql_agent", "reporter_agent"],
        agent_trace=[SQL_DONE],
    ))
    assert built.report is None
    assert "missing_policy_evidence" in _codes(built)


def test_report_requires_execution_trace():
    built = build_structured_report(_sql_state([{"amount": 10}], agent_trace=[]))
    assert built.report is None
    assert "report_sql_unverified" in _codes(built)


def test_table_preview_and_execution_limits_are_distinct():
    built = build_structured_report(_sql_state(
        [{"amount": i} for i in range(60)], rows_truncated=True,
    ))
    assert built.status == "partial"
    assert len(built.report.tables[0].rows) == 50
    assert built.report.tables[0].truncated
    assert {"report_table_preview", "truncated_data"} <= _codes(built)
    assert "60 صفًا" in built.report.summary


def test_report_nonfinite_and_unsupported_cells_are_not_fake_numbers():
    built = build_structured_report(_sql_state([{
        "nan": Decimal("NaN"), "inf": float("inf"), "blob": b"\x00", "amount": 2,
    }]))
    assert built.report.tables[0].rows == [[None, None, None, 2]]
    assert "report_cell_limited" in _codes(built)


def test_inconsistent_table_keeps_limitation_and_does_not_guess_columns():
    built = build_structured_report(_sql_state([{"amount": 1}, {"other": 2}]))
    assert built.status == "partial"
    assert not built.report.tables
    assert "report_table_schema" in _codes(built)


def test_report_warnings_preserve_upstream_information():
    previous = WarningItem(code="missing_values", message="قيم مفقودة")
    state = _sql_state([{"amount": 10}], warnings=[previous], result_status="partial")
    update = reporter_agent.reporter_agent_node(state)
    final = project_chat_result({**state, **update, "warnings": [previous, *update["warnings"]]})
    assert final["result_status"] == "partial"
    assert previous.model_dump() in final["warnings"]
    assert previous.model_dump() in final["report"]["warnings"]


def test_reports_do_not_call_cloud_model(monkeypatch):
    def forbidden(*args):
        pytest.fail("Structured report must not send evidence to a model")

    monkeypatch.setattr(reporter_agent, "get_llm", forbidden)
    monkeypatch.setattr(reporter_agent, "get_settings", forbidden)
    state = _sql_state([{"amount": 10}])
    update = reporter_agent.reporter_agent_node(state)
    assert update["report"] is not None
    assert update["result_status"] == "success"


def test_hybrid_report_intent_not_lost_when_supervisor_classifies_policy(monkeypatch):
    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    question = "تقرير عن المخالفين وفق اللائحة"
    state = {
        "question": question, "intent": "policy_query",
        "route_plan": ["rag_agent", "sql_agent", "reporter_agent"],
        "agent_trace": [RAG_DONE, SQL_DONE], "query_results": [{"count": 10}],
        "citations": [CITATION], "rows_truncated": False,
    }
    update = reporter_agent.reporter_agent_node(state)
    assert update["report"].tables and update["report"].citations


def test_report_transport_parity(client, monkeypatch):
    from app.api.v1.endpoints import chat as chat_endpoint
    from app.api.v1.endpoints import stream as stream_endpoint

    monkeypatch.setattr(
        supervisor, "get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )

    def sql(state):
        return {
            "query_results": [
                {"branch": "أ", "amount": Decimal("10.25")},
                {"branch": "ب", "amount": Decimal("20.50")},
            ],
            "sql_query": "SELECT branch, amount FROM v",
            "rows_truncated": False, "answer": "SQL", "agent_trace": [SQL_DONE],
        }

    monkeypatch.setattr(graph, "sql_agent_node", sql)
    compiled = graph.build_graph()
    monkeypatch.setattr(chat_endpoint, "bayan_graph", compiled)
    monkeypatch.setattr(stream_endpoint, "bayan_graph", compiled)
    payload = {"question": "تقرير عن مقارنة المبالغ", "conversation_id": "report-parity"}
    response = client.post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    rest = response.json()
    with client.stream("POST", "/api/v1/chat/stream", json=payload) as response:
        raw = "".join(response.iter_text())
    finals = [block for block in raw.split("\n\n") if block.startswith("event: final\n")]
    assert len(finals) == 1
    final = json.loads(finals[0].split("data: ", 1)[1])
    for key in ("report", "analysis", "answer", "warnings", "result_status"):
        assert rest[key] == final[key]
    report = ReportPayload.model_validate(final["report"])
    assert report.report_id is None
    assert report.tables[0].rows == [["أ", "10.25"], ["ب", "20.50"]]
    assert report.metrics and report.charts
    assert final["result_status"] == "success"
    assert final["agents"] == ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"]
