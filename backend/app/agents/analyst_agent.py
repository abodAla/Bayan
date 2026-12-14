"""Analyst node — deterministic descriptive statistics over acquired SQL evidence."""

import time

from app.agents.state import AgentState
from app.agents.statistics_engine import describe_dataset

ANALYST_AGENT_NAME = "analyst_agent"


def analyst_agent_node(state: AgentState) -> dict:
    """Calculate from actual SQL values; never query a database or call a model."""
    started = time.perf_counter()
    if state.get("error") or state.get("result_status") in ("refused", "failed", "clarification"):
        return {
            "agent_trace": [{
                "agent": ANALYST_AGENT_NAME, "note": "تجاوز التحليل لعدم صلاحية مسار البيانات",
                "status": "skipped", "duration_ms": 0,
            }],
        }
    result = describe_dataset(
        state.get("query_results") or [],
        question=state.get("resolved_question") or state.get("question", ""),
        metadata=state.get("data_metadata"),
        rows_truncated=state.get("rows_truncated"),
        sql_query=state.get("sql_query") or "",
    )
    answer = (
        result.analysis.summary if result.analysis is not None
        else "لا توجد صفوف مسترجعة لإجراء التحليل الإحصائي."
    )
    return {
        "analysis": result.analysis,
        "answer": answer,
        "result_status": result.status,
        "warnings": result.warnings,
        "agent_trace": [{
            "agent": ANALYST_AGENT_NAME,
            "note": (
                f"حساب حتمي: {len(result.analysis.metrics)} مؤشرًا من الصفوف المسترجعة"
                if result.analysis is not None else "لا توجد صفوف للتحليل"
            ),
            "status": "done" if result.analysis is not None else "skipped",
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }],
    }
