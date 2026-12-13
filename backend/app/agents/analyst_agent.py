"""Analyst boundary — Sprint 3 routing is ready; computations are a separate task.

Do not generate fake metrics or replace SQL evidence with a placeholder claim.
The next analytical-engine commit will implement deterministic calculations.
"""

from app.agents.state import AgentState
from app.schemas.analytics import WarningItem

ANALYST_AGENT_NAME = "analyst_agent"


def analyst_agent_node(state: AgentState) -> dict:
    """Preserve available evidence while explicitly marking analysis unavailable."""
    prior = state.get("answer") or ""
    message = "تم جلب البيانات، لكن التحليل الإحصائي التفصيلي لم يكتمل بعد."
    return {
        "answer": f"{prior}\n\n{message}".strip(),
        "result_status": "partial",
        "warnings": [WarningItem(code="analysis_unavailable", message=message)],
        "agent_trace": [{
            "agent": ANALYST_AGENT_NAME,
            "note": "محرك الحساب والتحليل غير منفذ بعد؛ حفظ نتائج الاستعلام",
            "status": "skipped",
        }],
    }
