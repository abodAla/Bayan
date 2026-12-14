"""One final-result projection for REST and SSE.

Only public result fields are projected. AuthorizationContext and internal
dataset metadata are never copied into the response.
"""

from app.schemas.analytics import WarningItem
from app.schemas.chat import CitationItem, ResultFields, TablePayload


def normalize_citations(raw: list | None) -> list[CitationItem]:
    if not raw:
        return []
    return [
        item if isinstance(item, CitationItem) else CitationItem.model_validate(item)
        for item in raw
    ]


def project_chat_result(state: dict) -> dict:
    rows = state.get("query_results") or []
    citations = normalize_citations(state.get("citations"))
    warnings = [
        WarningItem.model_validate(item) for item in (state.get("warnings") or [])
    ]
    status = state.get("result_status")
    trace = state.get("agent_trace") or []
    sql_ran = any(item.get("agent") == "sql_agent" for item in trace)
    if status is None:
        if state.get("route") == "refusal":
            status = "refused"
        elif state.get("error"):
            status = "partial" if rows or citations else "failed"
        elif sql_ran:
            status = "success" if rows else "empty"
        elif state.get("route") == "rag_agent":
            status = "success" if citations else "empty"
        elif state.get("answer"):
            status = "success"

    if state.get("error") and status not in ("refused", "clarification"):
        status = "partial" if rows or citations else "failed"

    # Terminal refusal/failure/clarification must not publish stale evidence.
    if status in ("refused", "failed", "clarification"):
        rows, citations = [], []

    if state.get("rows_truncated") and rows:
        if status in ("success", None):
            status = "partial"
        if not any(item.code == "truncated_data" for item in warnings):
            warnings.append(WarningItem(
                code="truncated_data", message="تم الاقتصاص عند حد صفوف التنفيذ."
            ))
    if status == "partial" and not warnings:
        warnings.append(WarningItem(
            code="partial_result", message="تعذر استكمال جزء من الطلب."
        ))
    fields = ResultFields(
        result_status=status,
        analysis=state.get("analysis") if status in ("success", "partial") else None,
        report=state.get("report") if status in ("success", "partial") else None,
        warnings=list({(w.code, w.message): w for w in warnings}.values()),
        result_id=state.get("result_id") if status in ("success", "partial") else None,
    )
    return {
        **fields.model_dump(mode="json"),
        "table": TablePayload.from_results(rows, truncated=bool(state.get("rows_truncated")))
        if rows else None,
        "citations": citations,
    }


def accumulate_public_update(state: dict, update: dict) -> None:
    """Mirror replacement/additive fields from graph updates without stale rows."""
    for key in ("route", "answer", "query_results", "rows_truncated", "error",
                "analysis", "report", "result_status", "result_id"):
        if key in update:
            state[key] = update[key]
    for key in ("citations", "warnings", "agent_trace"):
        if key in update and update[key]:
            state.setdefault(key, []).extend(update[key])
