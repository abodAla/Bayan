"""بناء مخطط LangGraph — مسارات Sprint 3 مع الحفاظ على مسارات Sprint 2.

الهيكل:
    START → supervisor → (توجيه شرطي)
                          ├── refusal       → END
                          ├── supervisor    → END (إجابة مباشرة عن استشارة عامة)
                          ├── sql_agent     ──► analyst_agent? ──► reporter_agent
                          ├── rag_agent     ──► sql_agent (هجين) أو reporter_agent (أو END)
                          ├── analyst_agent → reporter_agent (أو END)
                          └── reporter_agent→ END
"""

from langgraph.graph import END, START, StateGraph

from app.agents.analyst_agent import analyst_agent_node
from app.agents.execution_plan import next_step, valid_plan
from app.agents.node_guard import guarded_agent
from app.agents.policy_gate import grounded_policy_context
from app.agents.rag_agent import rag_agent_node
from app.agents.reporter_agent import reporter_agent_node
from app.agents.sql_agent import sql_agent_node
from app.agents.state import AgentState
from app.agents.supervisor import (
    DIRECT_ROUTE,
    REFUSAL_ROUTE,
    refusal_node,
    route_from_supervisor,
    supervisor_node,
)


def route_after_rag(state: AgentState) -> str:
    """تحديد الخطوة التالية بعد وكيل الاسترجاع وفق route_plan وحالة الأدلة."""
    if state.get("result_status") in ("refused", "clarification"):
        return END
    route, plan = state.get("route"), state.get("route_plan")
    step = next_step(route, plan, "rag_agent")
    if step == "sql_agent":
        if not state.get("error") and grounded_policy_context(
            state.get("citations") or [], state.get("policy_context") or ""
        ):
            return "sql_agent"
        return "reporter_agent"  # explicit partial/empty answer; do not query
    return "reporter_agent" if step == "reporter_agent" else END


def route_after_sql(state: AgentState) -> str:
    """تحديد الخطوة التالية بعد وكيل SQL وفق route_plan."""
    if state.get("result_status") in ("refused", "clarification"):
        return END
    route, plan = state.get("route"), state.get("route_plan")
    step = next_step(route, plan, "sql_agent")
    if step == "analyst_agent":
        if state.get("query_results") and not state.get("error"):
            return "analyst_agent"
        return "reporter_agent"
    return "reporter_agent" if step == "reporter_agent" else END


def route_after_analyst(state: AgentState) -> str:
    """Only the planned terminal reporter may follow analysis."""
    if state.get("result_status") in ("refused", "clarification"):
        return END
    step = next_step(state.get("route"), state.get("route_plan"), "analyst_agent")
    return "reporter_agent" if step == "reporter_agent" else END


def _checked_supervisor(state: AgentState) -> dict:
    try:
        update = supervisor_node(state)
        if not valid_plan(update.get("route"), update.get("route_plan")):
            raise ValueError("Invalid supervisor plan")
        return update
    except Exception:  # noqa: BLE001 — never default an invalid plan to SQL
        return {
            "route": DIRECT_ROUTE, "route_plan": [DIRECT_ROUTE],
            "result_status": "failed", "error": "invalid_execution_plan",
            "answer": "تعذر تحديد خطة تنفيذ آمنة. يرجى إعادة صياغة السؤال.",
            "agent_trace": [{
                "agent": "supervisor", "status": "failed",
                "note": "توقف آمن: خطة التنفيذ غير صالحة",
            }],
        }


def build_graph():
    """إنشاء مخطط الحالة الكامل وتجميعه (compile)."""
    graph = StateGraph(AgentState)

    graph.add_node("supervisor", _checked_supervisor)
    graph.add_node("refusal", refusal_node)
    graph.add_node("sql_agent", guarded_agent("sql_agent", sql_agent_node))
    graph.add_node("rag_agent", guarded_agent("rag_agent", rag_agent_node))
    graph.add_node("analyst_agent", guarded_agent("analyst_agent", analyst_agent_node))
    graph.add_node("reporter_agent", guarded_agent("reporter_agent", reporter_agent_node))

    graph.add_edge(START, "supervisor")

    graph.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            REFUSAL_ROUTE: "refusal",
            # المشرف أجاب مباشرة عن استشارة عامة — القناة تنتهي هنا
            DIRECT_ROUTE: END,
            "sql_agent": "sql_agent",
            "rag_agent": "rag_agent",
        },
    )

    graph.add_conditional_edges(
        "rag_agent",
        route_after_rag,
        {
            "sql_agent": "sql_agent",
            "reporter_agent": "reporter_agent",
            END: END,
        },
    )

    graph.add_conditional_edges(
        "sql_agent",
        route_after_sql,
        {
            "analyst_agent": "analyst_agent",
            "reporter_agent": "reporter_agent",
            END: END,
        },
    )

    graph.add_edge("refusal", END)
    graph.add_conditional_edges(
        "analyst_agent", route_after_analyst, {"reporter_agent": "reporter_agent", END: END}
    )
    graph.add_edge("reporter_agent", END)

    return graph.compile()


# المخطط الجاهز للاستخدام — تستورده نقطة نهاية المحادثة
bayan_graph = build_graph()
