"""AK-02 routing and result projection tests using controlled data, not live LLMs."""

from types import SimpleNamespace

import pytest

from app.agents import graph
from app.agents.result_projection import accumulate_public_update, project_chat_result
from app.agents.supervisor import SupervisorRouteDecision, build_route_plan, supervisor_node
from app.schemas.analytics import WarningItem


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("مرحبا", ["supervisor"]),
        ("احذف جدول الطلاب", ["refusal"]),
        ("كم عدد الموظفين؟", ["sql_agent", "reporter_agent"]),
        ("كم نسبة الطلاب المتخرجين؟", ["sql_agent", "reporter_agent"]),
        ("ما شروط الإجازة في اللائحة؟", ["rag_agent", "reporter_agent"]),
        ("قارن الإيرادات بين الشهرين", ["sql_agent", "analyst_agent", "reporter_agent"]),
        ("أعطني تقريرًا شاملًا عن الرسوم", ["sql_agent", "reporter_agent"]),
        ("تقرير عن لائحة الإجازات", ["rag_agent", "reporter_agent"]),
        ("حلل المخالفين وفق اللائحة", [
            "rag_agent", "sql_agent", "analyst_agent", "reporter_agent"
        ]),
        ("تقرير", ["supervisor"]),
    ],
)
def test_deterministic_plans(monkeypatch, question, expected):
    monkeypatch.setattr(
        "app.agents.supervisor.get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    route, plan, _ = build_route_plan(question)
    assert route == expected[0]
    assert plan == expected


def test_clarification_does_not_call_data_agents(monkeypatch):
    monkeypatch.setattr(
        "app.agents.supervisor.get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )
    result = supervisor_node({"question": "أريد تقرير"})
    assert result["route"] == "supervisor"
    assert result["result_status"] == "clarification"
    assert result["intent"] == "clarification"


def test_structured_routing_uses_custom_guidance(monkeypatch):
    monkeypatch.setattr(
        "app.agents.supervisor.get_settings", lambda: SimpleNamespace(llm_provider="ollama")
    )
    monkeypatch.setattr(
        "app.services.agent_instructions.service.effective_instructions",
        lambda key: "اختبار توجيه المشرف",
    )
    prompts = []

    class FakeLLM:
        def with_structured_output(self, schema):
            assert schema is SupervisorRouteDecision
            return self

        def invoke(self, prompt):
            prompts.append(prompt)
            return SupervisorRouteDecision(
                primary_route="reporter_agent", requires_analysis=True
            )

    monkeypatch.setattr("app.agents.supervisor.get_llm", lambda role: FakeLLM())
    route, plan, _ = build_route_plan("تقرير عن اتجاه المبيعات")
    assert route == "sql_agent"
    assert plan == ["sql_agent", "analyst_agent", "reporter_agent"]
    assert "اختبار توجيه المشرف" in prompts[0]
    assert "القراءة فقط" in prompts[0]


def _fake_sql(state):
    return {
        "query_results": [{"period": "January", "amount": 10}],
        "answer": "صف واحد",
        "agent_trace": [{"agent": "sql_agent", "note": "data", "status": "done"}],
    }


def _fake_rag(state):
    return {
        "citations": [{
            "doc_id": "d1", "doc_title": "Policy", "excerpt": "Maximum is 25%"
        }],
        "policy_context": "Maximum is 25%",
        "answer": "25%",
        "agent_trace": [{"agent": "rag_agent", "note": "evidence", "status": "done"}],
    }


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("قارن الإيرادات", ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"]),
        ("حلل المخالفين وفق اللائحة", [
            "supervisor", "rag_agent", "sql_agent", "analyst_agent", "reporter_agent"
        ]),
    ],
)
def test_compiled_analysis_flow(monkeypatch, question, expected):
    monkeypatch.setattr(graph, "sql_agent_node", _fake_sql)
    monkeypatch.setattr(graph, "rag_agent_node", _fake_rag)
    state = graph.build_graph().invoke({"question": question})
    assert [entry["agent"] for entry in state["agent_trace"]] == expected
    # The fake SQL gives just one row, without verified coverage or expression metadata.
    assert state["result_status"] == "partial"
    assert state["query_results"]
    assert state["analysis"].metrics
    assert "التحليل الإحصائي الوصفي" in state["answer"]
    projected = project_chat_result(state)
    assert projected["analysis"]["metrics"][0]["value"] == "1"
    assert "unknown_coverage" in {w["code"] for w in projected["warnings"]}


@pytest.mark.parametrize("error", [None, "db_unavailable"])
def test_empty_or_failed_sql_skips_analyst(monkeypatch, error):
    def empty_sql(state):
        result = {
            "query_results": [],
            "answer": "لا توجد بيانات",
            "agent_trace": [{"agent": "sql_agent", "note": "no rows", "status": "done"}],
        }
        if error:
            result["error"] = error
        return result

    monkeypatch.setattr(graph, "sql_agent_node", empty_sql)
    state = graph.build_graph().invoke({"question": "قارن الإيرادات"})
    assert [item["agent"] for item in state["agent_trace"]] == [
        "supervisor", "sql_agent", "reporter_agent"
    ]
    assert project_chat_result(state)["result_status"] == ("failed" if error else "empty")


@pytest.mark.parametrize("missing", ["citations", "policy_context", "error"])
def test_hybrid_blocks_sql_without_complete_evidence(monkeypatch, missing):
    def incomplete_rag(state):
        update = _fake_rag(state)
        if missing == "error":
            update["error"] = "retrieval_unavailable"
        else:
            update.pop(missing)
        return update

    def forbidden_sql(state):
        pytest.fail("SQL must not run without required policy evidence")

    monkeypatch.setattr(graph, "rag_agent_node", incomplete_rag)
    monkeypatch.setattr(graph, "sql_agent_node", forbidden_sql)
    state = graph.build_graph().invoke({"question": "حلل المخالفين وفق اللائحة"})
    assert [item["agent"] for item in state["agent_trace"]] == [
        "supervisor", "rag_agent", "reporter_agent"
    ]
    assert "لم يُنفذ الاستعلام" in state["answer"]
    assert project_chat_result(state)["result_status"] in {"empty", "partial"}


def test_projection_replaces_empty_updates_and_omits_internal_state():
    state = {
        "route": "sql_agent",
        "query_results": [{"id": 1}],
        "authorization_context": "must not be exposed",
    }
    accumulate_public_update(state, {
        "query_results": [], "analysis": None, "result_status": "empty"
    })
    result = project_chat_result(state)
    assert result["table"] is None and result["analysis"] is None
    assert result["result_status"] == "empty"
    assert "authorization_context" not in result


def test_projection_marks_truncation_without_fabricating_values():
    state = {"query_results": [{"count": 10}], "rows_truncated": True,
             "result_status": "success", "warnings": []}
    result = project_chat_result(state)
    assert result["result_status"] == "partial"
    assert result["table"].truncated
    assert result["warnings"][0] == WarningItem(
        code="truncated_data", message="تم الاقتصاص عند حد صفوف التنفيذ."
    ).model_dump()
