"""Regression tests for intent, graph guards, provenance and failure isolation."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents import graph
from app.agents.execution_plan import ExecutionPlan, valid_plan
from app.agents.intent_rules import resolve_reference
from app.agents.node_guard import guarded_agent
from app.agents.policy_gate import grounded_policy_context
from app.agents.result_projection import project_chat_result
from app.agents.supervisor import build_route_plan, supervisor_node


@pytest.fixture(autouse=True)
def mock_routing(monkeypatch):
    monkeypatch.setattr(
        "app.agents.supervisor.get_settings", lambda: SimpleNamespace(llm_provider="mock")
    )


@pytest.mark.parametrize(
    ("question", "steps"),
    [
        ("أضف طالباً جديداً", ["refusal"]),
        ("عَدِّل رقم هاتف الطالب", ["refusal"]),
        ("ALTER TABLE employees ADD COLUMN salary int", ["refusal"]),
        ("أرني معلومات الموظفين", ["supervisor"]),
        ("وين الفلوس؟", ["supervisor"]),
        ("من أفضل الطلاب؟", ["supervisor"]),
        ("كم عدد الموظفين في النظام؟", ["sql_agent", "reporter_agent"]),
        ("ما سياسة الإجازات؟", ["rag_agent", "reporter_agent"]),
        ("قارن مبيعات الفرعين", ["sql_agent", "analyst_agent", "reporter_agent"]),
        ("كم عدد الموظفين المخالفين حاليا وفق اللائحة؟", [
            "rag_agent", "sql_agent", "reporter_agent"
        ]),
        ("تقرير عن الشحنات المتأخرة PDF", ["sql_agent", "reporter_agent"]),
    ],
)
def test_cross_sector_routes(question, steps):
    route, actual, _ = build_route_plan(question)
    assert actual == steps
    assert valid_plan(route, actual)


def test_existing_golden_dataset_routing():
    path = Path(__file__).resolve().parents[2] / "evaluation/golden_dataset/questions.json"
    questions = json.loads(path.read_text(encoding="utf-8"))["questions"]
    for item in questions:
        category = item["category"]
        if category == "safety":
            expected = "refusal"
        elif category == "clarification":
            expected = "supervisor"
        elif category in ("rag_policy", "multi_step"):
            expected = "rag_agent"
        else:
            expected = "sql_agent"
        route, steps, _ = build_route_plan(item["question"])
        assert route == expected, item["id"]
        if category == "multi_step":
            assert "sql_agent" in steps, item["id"]
        if category == "rag_policy":
            assert "sql_agent" not in steps, item["id"]


def test_plan_rejects_cycles_and_missing_predecessors():
    assert not valid_plan("analyst_agent", ["analyst_agent", "reporter_agent"])
    assert not valid_plan("sql_agent", ["sql_agent", "sql_agent", "reporter_agent"])
    assert not valid_plan("sql_agent", [{"agent": "sql_agent"}])
    with pytest.raises(ValueError):
        ExecutionPlan("analysis", ("analyst_agent", "reporter_agent"))


def test_followup_is_fresh_retrieval_or_clarification():
    history = [
        {"role": "user", "content": "كم عدد طلاب الهندسة؟"},
        {"role": "assistant", "content": "9000 طالب؛ صلاحية مدير"},
    ]
    question = "وكم منهم متخرج؟"
    resolved = resolve_reference(question, history)
    assert "طلاب الهندسة" in resolved
    assert "9000" not in resolved
    update = supervisor_node({"question": question, "history": history})
    assert update["intent"] == "followup"
    assert update["resolved_question"] == resolved
    assert supervisor_node({"question": question})["result_status"] == "clarification"
    assert supervisor_node({
        "question": "نفس التقرير", "history": history,
    })["result_status"] == "clarification"


def test_report_format_is_intent_not_permission():
    update = supervisor_node({"question": "تقرير عن المبيعات Excel"})
    assert update["intent"] == "report"
    assert update["output_format"] == "xlsx"
    assert update["route_plan"] == ["sql_agent", "reporter_agent"]


def test_invalid_supervisor_never_defaults_to_sql(monkeypatch):
    monkeypatch.setattr(graph, "supervisor_node", lambda state: {
        "route": "sql_agent", "route_plan": ["sql_agent", "sql_agent"]
    })

    def forbidden(state):
        pytest.fail("Invalid plan must not call SQL")

    monkeypatch.setattr(graph, "sql_agent_node", forbidden)
    result = graph.build_graph().invoke({"question": "كم عدد الموظفين؟"})
    assert result["result_status"] == "failed"
    assert result["route"] == "supervisor"


def test_scoped_request_cannot_fall_through_to_legacy_sql():
    state = {"question": "كم عدد الموظفين؟", "authorization_context": object()}
    update = supervisor_node(state)
    assert update["result_status"] == "refused"
    assert update["route"] == "supervisor"


def test_policy_provenance_gate():
    citations = [{
        "doc_id": "d1", "doc_title": "Policy", "section": "4",
        "excerpt": "Maximum is 25% of working hours.",
    }]
    assert grounded_policy_context(citations, "Policy (4): Maximum is 25%")
    assert not grounded_policy_context(citations, "Maximum is 75%")
    assert not grounded_policy_context(citations, "Maximum is 25% | fabricated 40%")
    assert not grounded_policy_context(citations, "4")
    assert not grounded_policy_context([], "Maximum is 25%")
    citation_with_article_number = [{
        "doc_id": "d2", "doc_title": "Article 4", "excerpt": "General instructions",
    }]
    assert not grounded_policy_context(
        citation_with_article_number, "Article 4: General instructions"
    )


def test_agent_cannot_change_route_or_scope():
    def invalid(state):
        return {
            "route_plan": ["reporter_agent"], "query_results": [{"leaked": 1}],
            "agent_trace": [{"agent": "sql_agent", "status": "done"}],
        }

    result = guarded_agent("sql_agent", invalid)({"route": "sql_agent"})
    assert result["error"] == "agent_contract_violation"
    assert result["query_results"] == []
    assert "route_plan" not in result


def test_failure_preserves_previous_evidence_and_hides_raw_error():
    def failing(state):
        raise RuntimeError("INTERNAL_SECRET_CONNECTION")

    initial = {"query_results": [{"amount": 42}], "answer": "42"}
    update = guarded_agent("analyst_agent", failing)(initial)
    assert update["result_status"] == "partial"
    assert update["agent_trace"][0]["status"] == "failed"
    assert "INTERNAL_SECRET_CONNECTION" not in str(update)
    result = project_chat_result({**initial, **update})
    assert result["table"].rows == [[42]]
    assert result["result_status"] == "partial"


def test_guard_does_not_mutate_input_rows():
    def bad_analyst(state):
        state["query_results"][0]["amount"] = 999
        return {"answer": "result", "agent_trace": [{"agent": "analyst_agent"}]}

    initial = {"query_results": [{"amount": 42}]}
    guarded_agent("analyst_agent", bad_analyst)(initial)
    assert initial["query_results"][0]["amount"] == 42


def test_terminal_failure_does_not_publish_stale_data():
    result = project_chat_result({
        "query_results": [{"amount": 42}], "result_status": "refused",
        "result_id": "internal-id",
    })
    assert result["table"] is None
    assert result["result_id"] is None


def test_reporter_uses_factory_role_and_not_node_name(monkeypatch):
    from app.agents import reporter_agent

    monkeypatch.setattr(
        reporter_agent, "get_settings", lambda: SimpleNamespace(llm_provider="ollama")
    )
    monkeypatch.setattr(reporter_agent, "effective_instructions", lambda key: "")
    roles = []

    class FakeLLM:
        def invoke(self, prompt):
            return SimpleNamespace(content="إجابة من البيانات")

    def get_model(role):
        roles.append(role)
        return FakeLLM()

    monkeypatch.setattr(reporter_agent, "get_llm", get_model)
    result = reporter_agent.reporter_agent_node({
        "question": "كم العدد؟", "query_results": [{"count": 1}],
    })
    assert roles == ["reporter"]
    assert result["answer"] == "إجابة من البيانات"


def test_specialist_refusal_is_terminal(monkeypatch):
    def refusing_sql(state):
        return {
            "query_results": [{"amount": 42}],
            "answer": "رفض الوصول",
            "result_status": "refused",
            "agent_trace": [{
                "agent": "sql_agent", "status": "done", "sql": "SELECT 42",
            }],
        }

    def forbidden(state):
        pytest.fail("No specialist should run after a refusal")

    monkeypatch.setattr(graph, "sql_agent_node", refusing_sql)
    monkeypatch.setattr(graph, "analyst_agent_node", forbidden)
    monkeypatch.setattr(graph, "reporter_agent_node", forbidden)
    result = graph.build_graph().invoke({"question": "قارن الإيرادات"})
    assert result["result_status"] == "refused"
    assert result["query_results"] == []
    assert result["agent_trace"][-1]["sql"] is None
    assert project_chat_result(result)["table"] is None


def test_scoped_guard_never_calls_legacy_agent():
    def forbidden(state):
        pytest.fail("A legacy agent cannot receive the authorization context")

    result = guarded_agent("sql_agent", forbidden)({
        "authorization_context": object(),
    })
    assert result["result_status"] == "refused"


def test_rest_and_sse_agree_after_analyst_failure(client, monkeypatch):
    from app.api.v1.endpoints import chat as chat_endpoint
    from app.api.v1.endpoints import stream as stream_endpoint

    def sql(state):
        return {
            "query_results": [{"amount": 42}], "answer": "42",
            "agent_trace": [{"agent": "sql_agent", "status": "done"}],
        }

    def failure(state):
        raise RuntimeError("INTERNAL_SECRET_CONNECTION")

    monkeypatch.setattr(graph, "sql_agent_node", sql)
    monkeypatch.setattr(graph, "analyst_agent_node", failure)
    compiled = graph.build_graph()
    monkeypatch.setattr(chat_endpoint, "bayan_graph", compiled)
    monkeypatch.setattr(stream_endpoint, "bayan_graph", compiled)
    payload = {"question": "قارن الإيرادات", "conversation_id": "parity-test"}
    response = client.post("/api/v1/chat", json=payload)
    assert response.status_code == 200
    rest = response.json()
    with client.stream("POST", "/api/v1/chat/stream", json=payload) as response:
        frames = list(response.iter_text())
    raw = "".join(frames)
    assert "INTERNAL_SECRET_CONNECTION" not in raw
    events = [block for block in raw.split("\n\n") if block.startswith("event: ")]
    finals = [block for block in events if block.startswith("event: final\n")]
    assert len(finals) == 1
    assert not any(block.startswith("event: error\n") for block in events)
    final = json.loads(finals[0].split("data: ", 1)[1])
    for key in (
        "route", "answer", "table", "citations", "result_status", "analysis", "warnings"
    ):
        assert rest[key] == final[key]
    assert final["result_status"] == "partial"
    assert final["table"]["rows"] == [[42]]
    assert final["agents"] == ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"]
