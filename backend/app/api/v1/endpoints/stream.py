"""نقطة نهاية البث — تدفق أحداث الوكلاء مباشرة إلى العميل (SSE).

تستخدم نفس عقد الأحداث الدستوري (app/core/events.py):
  meta → agent_end (لكل عقدة تكتمل) → final
وأي فشل يتحول إلى حدث error واضح بدل قطع صامت للاتصال.

هذه النقطة هي المرجع الذي تستهلكه واجهة الاختبار الموحدة (/dev/playground)
وواجهة Next.js — عقد واحد، مستهلكان.
"""

import uuid
from collections.abc import Iterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.agents.graph import bayan_graph
from app.api.v1.endpoints.chat import (
    ChatRequest,
    _enforce_chat_rate_limit,
    _normalize_analysis,
    _normalize_chart,
    _normalize_citations,
    _normalize_report,
    _persist_history,
    _principal_or_401,
    _resolve_tenant_id,
)
from app.core.config import get_settings
from app.core.events import AgentEndPayload, ErrorPayload, FinalPayload, MetaPayload, sse_event
from app.core.logging import logger
from app.schemas.chat import TablePayload
from app.services.auth.roles import resolve_allowed_views
from app.services.auth.security.agent_access import AgentAccess, safe_history
from app.services.auth.security.masking import redact_text

router = APIRouter()

# ميزانية خطوات لكل طلب — تمنع دوران المخطط اللانهائي
_RECURSION_LIMIT = 10


def _node_payload(node_name: str, node_state: dict) -> AgentEndPayload:
    """تحويل حالة عقدة مكتملة إلى حمولة حدث agent_end وفق العقد."""
    trace = node_state.get("agent_trace") or []
    entry = next((t for t in trace if t.get("agent") == node_name), trace[-1] if trace else {})
    return AgentEndPayload(
        agent=node_name,
        status=entry.get("status", "done"),
        note=entry.get("note", ""),
        sql=entry.get("sql"),
        rows_count=entry.get("rows_count"),
        duration_ms=entry.get("duration_ms"),
    )


@router.post("/chat/stream")
def chat_stream(request: ChatRequest, http_request: Request) -> StreamingResponse:
    """بث إجابة السؤال عبر المخطط — أحداث SSE وفق العقد (هوية مطلوبة)."""
    principal = _principal_or_401(http_request)
    _enforce_chat_rate_limit(http_request)
    settings = get_settings()
    conversation_id = request.conversation_id or str(uuid.uuid4())
    tenant_id = _resolve_tenant_id(http_request)
    allowed_views = resolve_allowed_views(principal.roles, principal.allowed_views)
    access = AgentAccess.from_request(http_request, principal)
    question = redact_text(request.question)

    def event_stream() -> Iterator[str]:
        # 1) الحدث الأول دائماً: meta — هوية الطلب والمزوّد الحالي
        is_mock = settings.llm_provider == "mock"
        yield sse_event(
            "meta",
            MetaPayload(
                conversation_id=conversation_id,
                provider=settings.llm_provider,
                model="mock-deterministic" if is_mock else settings.llm_model,
                mode="mock" if is_mock else "real",
            ),
        )

        route = "sql_agent"
        answer = ""
        sql_query = ""
        agents: list[str] = []
        results: list[dict] = []
        raw_citations: list = []
        raw_analysis: dict | None = None
        raw_chart: dict | None = None
        raw_report: dict | None = None
        rows_truncated = False

        try:
            # 2) بث تحديثات المخطط — كل تحديث = عقدة اكتملت
            for update in access.stream(
                bayan_graph,
                {
                    "question": question,
                    "conversation_id": conversation_id,
                    "history": safe_history(request.history),
                    "tenant_id": tenant_id,
                    "allowed_views": allowed_views,
                    "agent_trace": [],
                    "citations": [],
                },
                config={"recursion_limit": _RECURSION_LIMIT},
            ):
                for node_name, node_state in (update or {}).items():
                    if not isinstance(node_state, dict):
                        continue
                    agents.append(node_name)
                    route = node_state.get("route", route) or route
                    answer = redact_text(node_state.get("answer") or answer)
                    sql_query = node_state.get("sql_query", "") or sql_query
                    results = node_state.get("query_results") or results
                    if node_state.get("citations"):
                        raw_citations.extend(node_state["citations"])
                    if node_state.get("analysis"):
                        raw_analysis = node_state["analysis"]
                    if node_state.get("chart"):
                        raw_chart = node_state["chart"]
                    if node_state.get("report"):
                        raw_report = node_state["report"]
                    rows_truncated = bool(node_state.get("rows_truncated", rows_truncated))
                    yield sse_event("agent_end", _node_payload(node_name, node_state))

            # 3) الحدث الختامي: الإجابة النهائية + جدول النتائج والمصادر والتحليل والرسم إن وُجدت
            table = (
                TablePayload.from_results(results, truncated=rows_truncated)
                if results
                else None
            )
            citations = _normalize_citations(raw_citations)
            analysis = _normalize_analysis(raw_analysis)
            chart = _normalize_chart(raw_chart)
            report = _normalize_report(raw_report)
            _persist_history(
                tenant_id=tenant_id, user_id=principal.user_id,
                conversation_id=conversation_id, question=question,
                answer=answer, agent_route=route, sql_query=sql_query,
            )
            yield sse_event(
                "final",
                FinalPayload(
                    conversation_id=conversation_id,
                    answer=answer,
                    route=route,
                    agents=agents,
                    table=table,
                    citations=citations,
                    analysis=analysis,
                    chart=chart,
                    report=report,
                ),
            )
        except Exception:
            logger.warning("تعذر إتمام بث المحادثة")
            yield sse_event(
                "error", ErrorPayload(code="graph_execution", message="تعذر إتمام المحادثة."),
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # يمنع البروكسيات من تجميع البث
        },
    )
