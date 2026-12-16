"""موجّه الإصدار الأول من واجهة بيان البرمجية."""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    agent_instructions,
    ai_settings,
    audit,
    auth,
    chat,
    conversations,
    documents,
    health,
    reports,
    stream,
    users,
)

api_router = APIRouter()
api_router.include_router(health.router, tags=["الصحة"])
api_router.include_router(auth.router, tags=["المصادقة"])
api_router.include_router(chat.router, tags=["المحادثة"])
api_router.include_router(stream.router, tags=["المحادثة"])
api_router.include_router(conversations.router, tags=["سجل المحادثات"])
api_router.include_router(documents.router, tags=["المستندات"])
api_router.include_router(ai_settings.router, tags=["إعدادات الذكاء"])
api_router.include_router(agent_instructions.router, tags=["هندسة أوامر الوكلاء"])
api_router.include_router(users.router, tags=["إدارة المستخدمين والأدوار"])
api_router.include_router(audit.router, tags=["التدقيق"])
api_router.include_router(reports.router, tags=["التقارير والتصدير"])
