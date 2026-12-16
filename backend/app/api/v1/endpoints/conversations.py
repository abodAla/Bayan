"""نقاط نهاية سجل المحادثات — /api/v1/conversations (هوية مطلوبة).

كل عملية مقيدة بنطاق مزدوج (المستأجر + المستخدم) من الهوية الموثقة نفسها —
لا معامل tenant/user من العميل أبداً (عزل إلزامي — توصية الفصل الثامن).

  GET    /conversations                قائمة محادثات صاحب الجلسة (الأحدث أولاً)
  GET    /conversations/{id}           محادثة واحدة برسائلها
  DELETE /conversations/{id}           حذف محادثة (لصاحبها فقط)
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from app.services.chat_history.service import (
    ChatHistoryError,
    get_chat_history_service,
)

router = APIRouter(prefix="/conversations", tags=["سجل المحادثات"])


def _principal_or_401(http_request: Request):
    principal = getattr(http_request.state, "principal", None)
    if principal is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "identity_required", "message": "المصادقة مطلوبة."},
        )
    return principal


@router.get("")
def list_conversations(http_request: Request, limit: int = 50) -> dict:
    principal = _principal_or_401(http_request)
    try:
        items = get_chat_history_service().list_conversations(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            limit=max(1, min(int(limit), 200)),
        )
    except ChatHistoryError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc
    return {"conversations": items, "count": len(items)}


@router.get("/{conversation_id}")
def get_conversation(conversation_id: str, http_request: Request) -> dict:
    principal = _principal_or_401(http_request)
    try:
        record = get_chat_history_service().get_conversation(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            conversation_id=conversation_id,
        )
    except ChatHistoryError as exc:
        status = 404 if exc.code == "not_found" else 400
        raise HTTPException(status_code=status, detail=exc.message) from exc
    return record


@router.delete("/{conversation_id}")
def delete_conversation(conversation_id: str, http_request: Request) -> dict:
    principal = _principal_or_401(http_request)
    try:
        get_chat_history_service().delete_conversation(
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            conversation_id=conversation_id,
        )
    except ChatHistoryError as exc:
        status = 404 if exc.code == "not_found" else 400
        raise HTTPException(status_code=status, detail=exc.message) from exc
    return {"deleted": True, "conversation_id": conversation_id}
