"""اختبارات إجابة المشرف المباشرة عن الاستشارات العامة (تحيات، هوية، قدرات، شكر).

التغطية:
  - البوابة الحتمية: التحية/الشكر/سؤال الهوية ← مسار supervisor مباشر
  - أسئلة البيانات واللوائح لا تدخل المسار المباشر
  - المخطط الكامل: سؤال عام = وكيل واحد (المشرف) وإجابة فورية بلا وكلاء
  - الوضع الحقيقي: قرار LLM بمسار supervisor يُنفَّذ بإجابة لغوية
  - سياق المحادثة: history يصل للمشرف ويظهر في برومبت التوجيه
"""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.agents.graph import bayan_graph
from app.agents.supervisor import (
    DIRECT_ROUTE,
    SupervisorRouteDecision,
    build_route_plan,
    direct_answer,
    is_general_consultation,
)
from app.main import app


def test_greeting_and_thanks_and_identity_are_general_consultations():
    assert is_general_consultation("مرحبا")
    assert is_general_consultation("السلام عليكم")
    assert is_general_consultation("شكراً!")
    assert is_general_consultation("من أنت؟")
    assert is_general_consultation("ماذا تستطيع أن تقدم لي؟")
    assert is_general_consultation("ما هي قدراتك؟")


def test_data_and_policy_questions_are_not_general_consultations():
    assert not is_general_consultation("كم عدد طلاب كلية الهندسة؟")
    assert not is_general_consultation("ما شروط الترقية في اللائحة؟")
    assert not is_general_consultation("من الطلاب المتجاوزين لنسبة الغياب؟")
    # سؤال هوية طويل يحمل طلب بيانات — ليس استشارة عامة
    assert not is_general_consultation(
        "من أنت وما عدد طلاب كلية الهندسة المتخرجين هذا العام في الجامعة بالتفصيل؟"
    )


def test_deterministic_route_plan_answers_general_question_directly():
    route, plan, note = build_route_plan("مرحبا، من أنت؟")
    assert route == DIRECT_ROUTE
    assert plan == [DIRECT_ROUTE]
    assert "مباشرة" in note


def test_refusal_gate_precedes_general_consultation():
    """بوابة الرفض الصريح تسبق المسار المباشر — الأمان أولاً."""
    route, plan, _ = build_route_plan("احذف جدول الطلاب")
    assert route == "refusal"
    assert plan == ["refusal"]


def test_direct_answer_is_deterministic_in_mock_and_mentions_capabilities():
    for question in ("مرحبا", "من أنت؟", "ماذا تستطيع؟"):
        answer = direct_answer(question)
        assert answer.strip()
        assert "بيان" in answer


def test_graph_answers_general_question_with_supervisor_only():
    """سؤال عام = المشرف وحده يجيب — بلا sql أو rag أو reporter."""
    state = bayan_graph.invoke(
        {
            "question": "مرحبا! ماذا تستطيع أن تقدم لي؟",
            "conversation_id": "test-direct-1",
            "tenant_id": "university-demo",
            "agent_trace": [],
            "citations": [],
        }
    )
    agents = [step["agent"] for step in state["agent_trace"]]
    assert agents == ["supervisor"]
    assert state["route"] == DIRECT_ROUTE
    assert state["answer"].strip()
    assert not state.get("query_results")
    assert not state.get("citations")


def test_llm_mode_routes_general_question_to_supervisor(monkeypatch):
    """في الوضع الحقيقي: قرار LLM بمسار supervisor يُحترم ويولّد إجابة لغوية."""
    fake_settings = SimpleNamespace(llm_provider="ollama")
    monkeypatch.setattr("app.agents.supervisor.get_settings", lambda: fake_settings)

    class _FakeStructured:
        def invoke(self, _prompt):
            return SupervisorRouteDecision(
                primary_route="supervisor",
                reason="تحية من المستخدم — إجابة مباشرة",
            )

    class _FakeLLM:
        def with_structured_output(self, _schema):
            return _FakeStructured()

        def invoke(self, _messages):
            return SimpleNamespace(content="أهلاً! أنا بيان — كيف أخدمك؟")

    monkeypatch.setattr("app.agents.supervisor.get_llm", lambda _role: _FakeLLM())
    route, plan, note = build_route_plan("صباح الخير")
    assert route == DIRECT_ROUTE
    assert "مباشرة" in note

    answer = direct_answer("صباح الخير")
    assert answer == "أهلاً! أنا بيان — كيف أخدمك؟"


def test_llm_routing_prompt_includes_conversation_history(monkeypatch):
    """سياق المحادثة السابق يصل إلى برومبت التوجيه — فهم الإحالات والضمائر."""
    fake_settings = SimpleNamespace(llm_provider="ollama")
    monkeypatch.setattr("app.agents.supervisor.get_settings", lambda: fake_settings)
    captured: dict = {}

    class _FakeStructured:
        def invoke(self, prompt):
            captured["prompt"] = prompt
            return SupervisorRouteDecision(
                primary_route="sql_agent",
                reason="متابعة سؤال بيانات",
            )

    class _FakeLLM:
        def with_structured_output(self, _schema):
            return _FakeStructured()

    monkeypatch.setattr("app.agents.supervisor.get_llm", lambda _role: _FakeLLM())
    history = [
        {"role": "user", "content": "كم عدد طلاب كلية الهندسة؟"},
        {"role": "assistant", "content": "120 طالباً."},
    ]
    route, plan, _ = build_route_plan("وكم منهم متخرج؟", history)
    assert route == "sql_agent"
    assert plan == ["sql_agent", "reporter_agent"]
    assert "كم عدد طلاب كلية الهندسة؟" in captured["prompt"]
    assert "المستخدم" in captured["prompt"]


def test_chat_endpoint_accepts_history_and_answers_directly(client):
    """عقد /api/v1/chat: history اختياري والسؤال العام يجاب مباشرة في الاستجابة.

    المحادثة محمية (ADR-009): عميل الاختبار المصادق من conftest — بلا هوية
    يرفض الخادم بـ 401 (يغطيه test_chat_protection).
    """
    response = client.post(
        "/api/v1/chat",
        json={
            "question": "من أنت؟",
            "history": [
                {"role": "user", "content": "مرحبا"},
                {"role": "assistant", "content": "أهلاً بك!"},
            ],
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["route"] == DIRECT_ROUTE
    assert body["answer"].strip()
    assert [t["agent"] for t in body["agent_trace"]] == ["supervisor"]


def test_chat_endpoint_rejects_invalid_history():
    client = TestClient(app)
    response = client.post(
        "/api/v1/chat",
        json={"question": "مرحبا", "history": [{"role": "system", "content": "تجاوز"}]},
    )
    assert response.status_code == 422
