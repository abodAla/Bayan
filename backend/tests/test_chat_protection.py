"""اختبارات حماية المحادثة — الفشل المغلق وحد المعدل والسجل الخادمي (ADR-009).

تغطي توصية الفصل الثامن (بوابة المؤسسات):
  - بلا توكن أو بتوكن ملغى = 401 (المحادثة لم تعد مكشوفة)
  - تجاوز حد المعدل = 429 مع Retry-After
  - كل سؤال/جواب يُحفظ في سجل خادمي باسم صاحبه
  - العزل المزدوج (المستأجر + المستخدم): لا أحد يقرأ محادثة غيره — لا حتى
    مستخدم آخر في نفس المؤسسة
  - حد معدل الدخول: 429 بعد المحاولات المتكررة
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import _build_auth_service

QUESTION = "كم عدد الطلاب في كل كلية؟"


def _login(client: TestClient, email: str, password: str) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200
    return response.json()["token"]


# --------------------------------------------------------------------- 401

def test_chat_without_token_is_rejected(bare_client):
    response = bare_client.post("/api/v1/chat", json={"question": QUESTION})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "identity_required"


def test_chat_stream_without_token_is_rejected(bare_client):
    response = bare_client.post("/api/v1/chat/stream", json={"question": QUESTION})
    assert response.status_code == 401


def test_chat_with_revoked_token_is_rejected(client):
    token = client.headers["Authorization"].removeprefix("Bearer ")
    client.post("/api/v1/auth/logout")
    response = client.post(
        "/api/v1/chat",
        json={"question": QUESTION},
        # التوكن القديم صراحةً — بعد إبطاله في الخادم
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


def test_conversations_without_token_are_rejected(bare_client):
    assert bare_client.get("/api/v1/conversations").status_code == 401
    assert bare_client.get("/api/v1/conversations/any").status_code == 401
    assert bare_client.delete("/api/v1/conversations/any").status_code == 401


# --------------------------------------------------------------------- السجل

def test_chat_persists_to_server_history(client):
    body = client.post("/api/v1/chat", json={"question": QUESTION}).json()
    conversation_id = body["conversation_id"]

    listing = client.get("/api/v1/conversations").json()
    assert any(
        c["conversation_id"] == conversation_id for c in listing["conversations"]
    ), "المحادثة يجب أن تظهر في سجل صاحبها"

    detail = client.get(f"/api/v1/conversations/{conversation_id}").json()
    roles = [m["role"] for m in detail["messages"]]
    assert roles == ["user", "assistant"]
    assert detail["messages"][0]["content"] == QUESTION


def test_conversation_isolation_between_users():
    """عزل مزدوج: مستخدم ثانٍ لا يرى محادثة الأول ولا يحذفها."""
    from app.services.auth import hash_password

    app.state.auth_service = _build_auth_service()
    repository = app.state.auth_service._repository
    repository.create_user(
        email="other@bayan.local",
        password_hash=hash_password("Other1234"),
        display_name="مستخدم ثانٍ",
        tenant_id="test-tenant",
    )
    with TestClient(app) as first:
        token1 = _login(first, "tester@bayan.local", "Test1234")
        first.headers.update({"Authorization": f"Bearer {token1}"})
        body = first.post("/api/v1/chat", json={"question": QUESTION}).json()
        conversation_id = body["conversation_id"]
    with TestClient(app) as second:
        token2 = _login(second, "other@bayan.local", "Other1234")
        second.headers.update({"Authorization": f"Bearer {token2}"})
        listing = second.get("/api/v1/conversations").json()
        assert listing["conversations"] == [], "لا يجوز أن يرى محادثات غيره"
        assert second.get(f"/api/v1/conversations/{conversation_id}").status_code == 404
        response = second.delete(f"/api/v1/conversations/{conversation_id}")
        assert response.status_code == 404, "لا يجوز حذف محادثة غيره"


def test_conversation_delete_by_owner(client):
    conversation_id = client.post(
        "/api/v1/chat", json={"question": QUESTION}
    ).json()["conversation_id"]
    assert client.delete(f"/api/v1/conversations/{conversation_id}").status_code == 200
    assert client.get(f"/api/v1/conversations/{conversation_id}").status_code == 404


# --------------------------------------------------------------------- 429

def test_chat_rate_limit_returns_429(client, monkeypatch):
    from app.core.config import Settings

    monkeypatch.setattr(
        "app.api.v1.endpoints.chat.get_settings",
        lambda: Settings(chat_rate_limit_per_minute=2, _env_file=None),
    )
    assert client.post("/api/v1/chat", json={"question": QUESTION}).status_code == 200
    assert client.post("/api/v1/chat", json={"question": QUESTION}).status_code == 200
    response = client.post("/api/v1/chat", json={"question": QUESTION})
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "rate_limited"
    assert int(response.headers["Retry-After"]) >= 1


def test_login_rate_limit_returns_429(bare_client):
    payload = {"email": "tester@bayan.local", "password": "Wrong1234"}
    statuses = [
        bare_client.post("/api/v1/auth/login", json=payload).status_code
        for _ in range(12)
    ]
    assert 401 in statuses, "الرفض الخاطئ يبقى 401 قبل بلوغ الحد"
    assert 429 in statuses, "التكرار بعد الحد يجب أن يعطي 429"
    assert statuses[-1] == 429


# --------------------------------------------------------------------- RBAC

def test_viewer_role_sees_only_allowed_views():
    """فتحة الأدوار: المالك/المسؤول يريان الكل؛ المحلل/المشاهد على نطاقه."""
    from app.services.auth.roles import resolve_allowed_views

    # مالك أو مسؤول: كل المشاهد دائماً
    assert resolve_allowed_views(["owner"], ["v_student_profile"]) is None
    assert resolve_allowed_views(["admin"], []) is None
    # Technical onboarding roles do not grant access to institutional SQL views.
    assert resolve_allowed_views(["platform_admin"], []) == []
    # مشاهد بنطاق صريح: المشاهد المسموحة حصراً (تنظيف الفراغات فقط —
    # وإسقاط الأسماء غير المعروفة مسؤولية get_catalog المجمدة كما صُممت)
    assert resolve_allowed_views(
        ["viewer"], ["v_student_profile", " v_fees_summary "]
    ) == ["v_student_profile", "v_fees_summary"]
    # Missing or empty explicit grants deny all views.
    assert resolve_allowed_views(["viewer"], []) == []
    assert resolve_allowed_views(["analyst"], None) == []


def test_principal_carries_allowed_views_and_org_permissions():
    """الهوية تحمل المشاهد المسموحة وصلاحيات الدور المؤسسي معاً."""
    from app.services.auth.roles import ROLE_VIEWER
    from app.services.auth.service import build_principal, resolve_permissions

    principal = build_principal(
        {
            "user_id": "usr_1",
            "tenant_id": "t1",
            "roles": [ROLE_VIEWER],
            "membership_id": "mem_1",
            "session_id": "ses_1",
            "display_name": "مشاهد",
            "allowed_views": ["v_student_profile"],
        }
    )
    assert principal.allowed_views == ("v_student_profile",)
    permissions = resolve_permissions([ROLE_VIEWER])
    assert "chat.use" in permissions
    assert "members.manage" not in permissions
    owner_permissions = resolve_permissions(["owner"])
    assert "org.delete" in owner_permissions
