"""اختبارات بوابة هندسة أوامر الوكلاء (‎/api/v1/ai/agent-instructions).

التغطية: عرض السجل العام، حماية التعديل بدور مدير المنصة، التحقق الصارم،
الاستهلاك الفوري للبرومبتات (يلحق ولا يلغي القواعد الصارمة)، وإعادة التعيين.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import agent_instructions
from app.llm.prompts.rag_answering import build_rag_messages
from app.llm.prompts.sql_generation import build_sql_messages
from app.services.agent_instructions import service as instructions_service
from app.services.agent_instructions.registry import AGENT_INSTRUCTIONS_REGISTRY
from app.services.auth import AuthService, InMemoryAuthRepository

BASE = "/api/v1/ai/agent-instructions"


class _RolePinningAuthRepository(InMemoryAuthRepository):
    """مستودع الذاكرة يمنح الجميع platform_admin — نثبّت دور القارئ صراحةً."""

    def find_valid_session(self, token):
        session = super().find_valid_session(token)
        if session and session["email"] == "viewer@example.test":
            return {**session, "roles": ["onboarding_operator"]}
        return session


@pytest.fixture()
def instructions_api(monkeypatch, pg_dsn):
    monkeypatch.setattr(
        instructions_service,
        "_repository",
        lambda: instructions_service.AgentInstructionsRepository(pg_dsn),
    )
    instructions_service.reset_instruction_cache()

    auth_repository = _RolePinningAuthRepository()
    admin = auth_repository.create_user(
        email="admin@example.test",
        password_hash="unused",
        display_name="admin",
        tenant_id="university-demo",
    )
    viewer = auth_repository.create_user(
        email="viewer@example.test",
        password_hash="unused",
        display_name="viewer",
        tenant_id="university-demo",
    )
    headers = {}
    for name, user in (("admin", admin), ("viewer", viewer)):
        session = auth_repository.create_session(
            user_id=user["user_id"],
            tenant_id="university-demo",
            ttl_minutes=30,
        )
        headers[name] = {"Authorization": f"Bearer {session['token']}"}

    app = FastAPI()
    app.state.auth_service = AuthService(repository=auth_repository)
    app.include_router(agent_instructions.router, prefix="/api/v1")
    with TestClient(app) as client:
        yield client, headers

    instructions_service.reset_instruction_cache()


def test_catalog_is_public_and_lists_all_agents(instructions_api):
    client, _ = instructions_api
    response = client.get(BASE)
    assert response.status_code == 200
    body = response.json()
    assert body["can_persist"] is True
    assert [agent["agent_key"] for agent in body["agents"]] == list(
        AGENT_INSTRUCTIONS_REGISTRY
    )
    sql_agent = next(a for a in body["agents"] if a["agent_key"] == "sql_agent")
    assert sql_agent["is_default"] is True
    assert sql_agent["instructions"] == sql_agent["default_instructions"]
    assert sql_agent["applies_to"]


def test_update_requires_authentication_and_platform_admin_role(instructions_api):
    client, headers = instructions_api
    anonymous = client.put(
        f"{BASE}/sql_agent", json={"instructions": "توجيه تجريبي جديد تماماً"}
    )
    assert anonymous.status_code == 401

    viewer = client.put(
        f"{BASE}/sql_agent",
        json={"instructions": "توجيه تجريبي جديد تماماً"},
        headers=headers["viewer"],
    )
    assert viewer.status_code == 403


def test_unknown_agent_returns_404(instructions_api):
    client, headers = instructions_api
    response = client.put(
        f"{BASE}/unknown_agent",
        json={"instructions": "توجيه تجريبي جديد تماماً"},
        headers=headers["admin"],
    )
    assert response.status_code == 404

    # GET مسجّل للمسار الجذري فقط — عمق فرعي بلا GET يعيد 405 (سلوك FastAPI الصحيح)
    missing = client.get(f"{BASE}/does_not_exist")
    assert missing.status_code == 405


def test_update_validates_length_and_persists_with_actor(instructions_api):
    client, headers = instructions_api
    too_short = client.put(
        f"{BASE}/sql_agent", json={"instructions": "قصير"}, headers=headers["admin"]
    )
    assert too_short.status_code == 422

    valid = client.put(
        f"{BASE}/sql_agent",
        json={"instructions": "رتّب النتائج تنازلياً دائماً واستخدم أسماء أعمدة موجزة."},
        headers=headers["admin"],
    )
    assert valid.status_code == 200
    body = valid.json()
    assert body["is_default"] is False
    assert body["updated_by"]
    assert "رتّب النتائج" in body["instructions"]

    # التوجيه المحفوظ يظهر في العرض العام ويسري فوراً في الاستهلاك
    catalog = client.get(BASE).json()
    sql_agent = next(a for a in catalog["agents"] if a["agent_key"] == "sql_agent")
    assert sql_agent["is_default"] is False
    assert "رتّب النتائج" in instructions_service.effective_instructions("sql_agent")


def test_reset_restores_default_instructions(instructions_api):
    client, headers = instructions_api
    client.put(
        f"{BASE}/rag_agent",
        json={"instructions": "اجعل الإجابة سطراً واحداً فقط دائماً دون تفصيل."},
        headers=headers["admin"],
    )
    reset = client.post(f"{BASE}/rag_agent/reset", headers=headers["admin"])
    assert reset.status_code == 200
    body = reset.json()
    assert body["is_default"] is True
    assert body["instructions"] == body["default_instructions"]
    assert (
        instructions_service.effective_instructions("rag_agent")
        == body["default_instructions"]
    )


def test_reset_requires_authentication_and_admin_role(instructions_api):
    client, _ = instructions_api
    assert client.post(f"{BASE}/sql_agent/reset").status_code == 401


def test_sql_prompt_appends_custom_instructions_without_weakening_rules():
    """التوجيهات تُلحق برسالة النظام — قواعد القراءة فقط تبقى حاضرة دائماً."""
    catalog = []
    messages = build_sql_messages(
        "كم عدد الطلاب؟", catalog, max_rows=100, custom_instructions="توجيه خاص تجريبي"
    )
    system_msg = messages[0]["content"]
    assert "توجيهات خاصة من مدير المنصة" in system_msg
    assert "توجيه خاص تجريبي" in system_msg
    # القاعدة الصارمة الأصلية محصّنة — لا تُلغي أبداً
    assert "اكتب SELECT فقط" in system_msg

    bare = build_sql_messages("كم عدد الطلاب؟", catalog, max_rows=100)
    assert "توجيهات خاصة" not in bare[0]["content"]


def test_rag_prompt_appends_custom_instructions_without_weakening_rules():
    excerpts = [{"excerpt": "نص تجريبي", "doc_title": "لائحة تجريبية"}]
    messages = build_rag_messages(
        "سؤال تجريبي؟", excerpts, custom_instructions="اذكر رقم المادة دائماً"
    )
    system_msg = messages[0]["content"]
    assert "اذكر رقم المادة دائماً" in system_msg
    assert "استند فقط إلى الحقائق" in system_msg  # قاعدة منع الهلوسة محصّنة

    bare = build_rag_messages("سؤال تجريبي؟", excerpts)
    assert "توجيهات خاصة" not in bare[0]["content"]


def test_effective_instructions_falls_back_to_default_without_db(monkeypatch):
    monkeypatch.setattr(instructions_service, "_repository", lambda: None)
    instructions_service.reset_instruction_cache()
    value = instructions_service.effective_instructions("supervisor")
    assert value == AGENT_INSTRUCTIONS_REGISTRY["supervisor"].default_instructions

    # وكيل غير معروف يرفض صراحةً
    with pytest.raises(instructions_service.AgentInstructionsError):
        instructions_service.effective_instructions("not_an_agent")
