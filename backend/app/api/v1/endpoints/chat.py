"""نقطة نهاية المحادثة — البوابة الرئيسية للمستخدم إلى وكلاء بيان.

تستقبل السؤال العربي، تمرّره عبر مخطط LangGraph (Supervisor يوجّه للوكلاء)،
وتعيد الإجابة مع أثر التنفيذ (أي وكيل شارك وبأي ترتيب) والجدول والمصادر إن وُجدت.
"""

import uuid

from fastapi import APIRouter, Request

from app.agents.execution_plan import MAX_GRAPH_STEPS
from app.agents.graph import bayan_graph
from app.agents.result_projection import project_chat_result
from app.core.config import get_settings
from app.core.logging import logger
from app.schemas.chat import ChatRequest, ChatResponse

router = APIRouter()


def _resolve_tenant_id(http_request: Request) -> str:
    principal = getattr(http_request.state, "principal", None)
    tenant_id = getattr(principal, "tenant_id", "") if principal is not None else ""
    return tenant_id or get_settings().catalog_tenant_id


@router.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest, http_request: Request) -> ChatResponse:
    """معالجة سؤال عربي عبر سلسلة الوكلاء وإرجاع الإجابة."""
    conversation_id = request.conversation_id or str(uuid.uuid4())
    tenant_id = _resolve_tenant_id(http_request)
    logger.info("طلب محادثة وارد [%s]", conversation_id[:8])

    state = bayan_graph.invoke(
        {
            "question": request.question,
            "conversation_id": conversation_id,
            "history": [turn.model_dump() for turn in request.history],
            "tenant_id": tenant_id,
            "agent_trace": [],
            "citations": [],
        },
        config={"recursion_limit": MAX_GRAPH_STEPS},
    )

    return ChatResponse(
        conversation_id=conversation_id,
        question=request.question,
        answer=state.get("answer", ""),
        route=state.get("route", ""),
        agent_trace=state.get("agent_trace", []),
        **project_chat_result(state),
    )
