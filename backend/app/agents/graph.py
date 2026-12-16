"""بناء مخطط LangGraph — سلسلة وكلاء بيان الكاملة (Sprint 3).

الهيكل:
    START → supervisor → (توجيه شرطي)
                          ├── refusal       → END
                          ├── supervisor    → END (إجابة مباشرة عن استشارة عامة)
                          ├── sql_agent     ──► analyst_agent (تحليلي) أو reporter_agent (أو END)
                          ├── rag_agent     ──► sql_agent (هجين) أو reporter_agent (أو END)
                          ├── analyst_agent ──► reporter_agent (أو END)
                          └── reporter_agent→ END
"""

from langgraph.graph import END, START, StateGraph

from app.agents.analyst_agent import analyst_agent_node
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
    plan = state.get("route_plan") or []
    # المسار الهجين: الانتقال إلى sql_agent فقط إذا وُجدت أدلة/معيار مستخرج
    if "sql_agent" in plan:
        has_grounding = bool(state.get("citations") or state.get("policy_context"))
        if has_grounding and not state.get("error"):
            return "sql_agent"
    if "reporter_agent" in plan:
        return "reporter_agent"
    return END


def route_after_sql(state: AgentState) -> str:
    """تحديد الخطوة التالية بعد وكيل SQL وفق route_plan."""
    plan = state.get("route_plan") or []
    if "analyst_agent" in plan and not state.get("error"):
        return "analyst_agent"
    if "reporter_agent" in plan:
        return "reporter_agent"
    return END


def route_after_analyst(state: AgentState) -> str:
    """تحديد الخطوة التالية بعد وكيل المحلل وفق route_plan."""
    plan = state.get("route_plan") or []
    if "reporter_agent" in plan:
        return "reporter_agent"
    return END


def build_graph():
    """إنشاء مخطط الحالة الكامل وتجميعه (compile)."""
    graph = StateGraph(AgentState)

    graph.add_node("supervisor", supervisor_node)
    graph.add_node("refusal", refusal_node)
    graph.add_node("sql_agent", sql_agent_node)
    graph.add_node("rag_agent", rag_agent_node)
    graph.add_node("analyst_agent", analyst_agent_node)
    graph.add_node("reporter_agent", reporter_agent_node)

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
            "analyst_agent": "analyst_agent",
            "reporter_agent": "reporter_agent",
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

    graph.add_conditional_edges(
        "analyst_agent",
        route_after_analyst,
        {
            "reporter_agent": "reporter_agent",
            END: END,
        },
    )

    graph.add_edge("refusal", END)
    graph.add_edge("reporter_agent", END)

    return graph.compile()


# المخطط الجاهز للاستخدام — تستورده نقطة نهاية المحادثة
bayan_graph = build_graph()
