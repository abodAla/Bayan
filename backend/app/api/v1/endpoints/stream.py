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
from app.agents.result_projection import accumulate_public_update, project_chat_result
from app.api.v1.endpoints.chat import ChatRequest, _resolve_tenant_id
from app.core.config import get_settings
from app.core.events import AgentEndPayload, ErrorPayload, FinalPayload, MetaPayload, sse_event
from app.core.logging import logger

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
    """بث إجابة السؤال عبر المخطط — أحداث SSE حسب العقدة المكتملة."""
    settings = get_settings()
    conversation_id = request.conversation_id or str(uuid.uuid4())
    tenant_id = _resolve_tenant_id(http_request)
    logger.info("بث وارد [%s]: %s", conversation_id[:8], request.question)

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

        state: dict = {"route": "sql_agent", "answer": ""}
        agents: list[str] = []

        try:
            # 2) بث تحديثات المخطط — كل تحديث = عقدة اكتملت
            for update in bayan_graph.stream(
                {
                    "question": request.question,
                    "conversation_id": conversation_id,
                    "history": [turn.model_dump() for turn in request.history],
                    "tenant_id": tenant_id,
                    "agent_trace": [],
                    "citations": [],
                },
                config={"recursion_limit": _RECURSION_LIMIT},
            ):
                for node_name, node_state in (update or {}).items():
                    if not isinstance(node_state, dict):
                        continue
                    agents.append(node_name)
                    accumulate_public_update(state, node_state)
                    yield sse_event("agent_end", _node_payload(node_name, node_state))

            # 3) الحدث الختامي: الإجابة النهائية + جدول النتائج والمصادر إن وُجدت
            yield sse_event(
                "final",
                FinalPayload(
                    conversation_id=conversation_id,
                    answer=state.get("answer", ""),
                    route=state.get("route", "sql_agent"),
                    agents=agents,
                    **project_chat_result(state),
                ),
            )
        except Exception:  # noqa: BLE001 — لا ترسل الاستثناء الداخلي للعميل
            logger.exception("فشل بث المحادثة [%s]", conversation_id[:8])
            yield sse_event(
                "error",
                ErrorPayload(code="graph_execution", message="تعذر استكمال الطلب. حاول مرة أخرى."),
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # يمنع البروكسيات من تجميع البث
        },
    )
