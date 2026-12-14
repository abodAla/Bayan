"""Guard agent state updates and preserve usable evidence on execution failure.

This is an orchestration boundary, not the SQL AST or resource authorization
boundary. In particular, it does not turn legacy demo queries into scoped queries.
"""

import time
from collections.abc import Callable
from copy import deepcopy

from app.agents.state import AgentState
from app.core.logging import logger
from app.schemas.analytics import AnalysisPayload, WarningItem
from app.schemas.chat import AgentTraceEntry, CitationItem, ReportPayload

_COMMON = frozenset({"answer", "agent_trace", "error", "warnings", "result_status"})
_OWNED = {
    "sql_agent": _COMMON | {"sql_query", "query_results", "rows_truncated", "data_metadata"},
    "rag_agent": _COMMON | {"citations", "rag_context", "policy_context"},
    "analyst_agent": _COMMON | {"analysis"},
    "reporter_agent": _COMMON | {"report", "result_id"},
}
_SAFE_ERRORS = frozenset({
    "db_unavailable", "retrieval_unavailable", "llm_unavailable",
    "tenant_isolation_violation", "agent_execution_failed", "agent_contract_violation",
})
_LABELS = {
    "sql_agent": "استعلام البيانات", "rag_agent": "استرجاع المستندات",
    "analyst_agent": "التحليل", "reporter_agent": "إعداد الإجابة",
}


def _failure(name: str, state: AgentState, started: float, code: str) -> dict:
    usable = bool(state.get("query_results") or state.get("citations"))
    message = f"تعذر استكمال {_LABELS[name]}."
    answer = (state.get("answer") or "").strip() if usable else ""
    update = {
        "answer": f"{answer}\n\n{message}".strip(),
        "error": code,
        "result_status": "partial" if usable else "failed",
        "warnings": [WarningItem(code=code, message=message)],
        "agent_trace": [{
            "agent": name, "note": message, "status": "failed",
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }],
    }
    if name == "sql_agent":
        update.update(query_results=[], sql_query="", rows_truncated=False)
    elif name == "rag_agent":
        update.update(citations=[], rag_context=[], policy_context="")
    elif name == "analyst_agent":
        update["analysis"] = None
    elif name == "reporter_agent":
        update["report"] = None
    return update


def _validate_update(name: str, update: dict) -> dict:
    if not isinstance(update, dict) or set(update) - _OWNED[name]:
        raise ValueError("Agent attempted an out-of-contract state update")
    entries = update.get("agent_trace")
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError("Each specialist must emit one execution trace")
    entry = AgentTraceEntry.model_validate(entries[0])
    if entry.agent != name or entry.status not in ("done", "failed", "skipped"):
        raise ValueError("Invalid specialist trace")
    # Retain existing optional diagnostic fields, while ensuring a plain dict.
    raw_entry = entries[0]
    update["agent_trace"] = [
        {**raw_entry, **entry.model_dump()} if isinstance(raw_entry, dict)
        else entry.model_dump()
    ]
    if "answer" in update and not isinstance(update["answer"], str):
        raise ValueError("Invalid answer")
    if "error" in update and not isinstance(update["error"], str):
        raise ValueError("Invalid error")
    if "warnings" in update:
        update["warnings"] = [WarningItem.model_validate(w) for w in update["warnings"]]
    if update.get("result_status") not in (
        None, "success", "empty", "partial", "clarification", "refused", "failed"
    ):
        raise ValueError("Invalid result status")
    if name == "sql_agent":
        rows = update.get("query_results")
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or any(not isinstance(key, str) for key in row)
            for row in rows
        ):
            raise ValueError("SQL must return an explicit row list")
        if "rows_truncated" in update and type(update["rows_truncated"]) is not bool:
            raise ValueError("Invalid truncation flag")
    if name == "rag_agent":
        citations = update.get("citations", [])
        if not isinstance(citations, list):
            raise ValueError("Invalid citations")
        update["citations"] = [CitationItem.model_validate(c).model_dump() for c in citations]
        if not isinstance(update.get("policy_context", ""), str):
            raise ValueError("Invalid policy context")
    if name == "analyst_agent" and update.get("analysis") is not None:
        update["analysis"] = AnalysisPayload.model_validate(update["analysis"])
    if name == "reporter_agent" and update.get("report") is not None:
        update["report"] = ReportPayload.model_validate(update["report"])
    return update


def guarded_agent(name: str, node: Callable[[AgentState], dict]) -> Callable:
    """Return a LangGraph node with scoped writes, safe trace and no hidden retries."""
    def run(state: AgentState) -> dict:
        started = time.perf_counter()
        if state.get("authorization_context") is not None:
            # Until the grant-aware services are integrated, never invoke legacy agents
            # for an explicitly scoped request (even when called outside build_graph).
            update = _failure(name, state, started, "scope_not_integrated")
            update.update(
                answer="مسار التفويض المؤسسي غير متاح؛ لم تُقرأ أي بيانات.",
                result_status="refused",
            )
            return update
        if state.get("result_status") in ("refused", "clarification"):
            return {
                "agent_trace": [{
                    "agent": name, "status": "skipped",
                    "note": "لم ينفذ الوكيل بعد انتهاء الطلب",
                    "duration_ms": 0,
                }],
            }
        try:
            # Copy mutable inputs to prevent accidental mutation of shared evidence.
            local = deepcopy(dict(state))
            if name in ("sql_agent", "rag_agent") and state.get("resolved_question"):
                local["question"] = state["resolved_question"]
            update = node(local)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Agent %s failed (%s)", name, type(exc).__name__)
            return _failure(name, state, started, "agent_execution_failed")
        try:
            update = _validate_update(name, update)
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Agent %s contract rejected (%s)", name, type(exc).__name__)
            return _failure(name, state, started, "agent_contract_violation")

        trace = update["agent_trace"][0]
        error = update.get("error")
        if error or trace.get("status") == "failed" or update.get("result_status") == "failed":
            code = error if error in _SAFE_ERRORS else "agent_execution_failed"
            failure = _failure(name, state, started, code)
            # Valid RAG excerpts can still be returned if synthesis failed;
            # never hand their incomplete policy context to SQL.
            if name == "rag_agent" and update.get("citations"):
                failure["citations"] = update["citations"]
                failure["result_status"] = "partial"
            return failure
        if update.get("result_status") == "refused":
            # Refusal is terminal and must not forward new evidence to another agent.
            if name == "sql_agent":
                update.update(query_results=[], sql_query="", rows_truncated=False)
            elif name == "rag_agent":
                update.update(citations=[], rag_context=[], policy_context="")
            elif name == "analyst_agent":
                update["analysis"] = None
            elif name == "reporter_agent":
                update["report"] = None
            update["agent_trace"][0].update(sql=None, rows_count=None)
        if state.get("result_status") == "partial" and update.get("result_status") == "success":
            update["result_status"] = "partial"
        return update

    return run
