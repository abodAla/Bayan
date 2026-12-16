"""تهيئة مشتركة لاختبارات بيان."""

import os

# حتمية بيئة الاختبار (ADR-009): اختبارات العقد المجمد (test_catalog_contract)
# تختبر ضمانات get_catalog فوق v1 الثابتة تحديدًا — بمعزل عن وجود قاعدة حية
# مفهرسة لذلك المستأجر. الوضع auto يُختبر حصرًا في test_catalog_v2_switch
# بمزوّدات بديلة محقونة، والتكامل الحي يغطيه اختبار pgvector الفعلي.
os.environ.setdefault("CATALOG_SOURCE", "static_v1")

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(autouse=True)
def _isolated_singletons():
    """عزل الخدمات المشتركة بين الاختبارات — حد المعدل وسجل المحادثات."""
    from app.services.chat_history.service import reset_chat_history_service
    from app.services.ratelimit import reset_rate_limiter

    reset_rate_limiter()
    reset_chat_history_service()
    yield
    reset_rate_limiter()
    reset_chat_history_service()


def _build_auth_service():
    """خدمة مصادقة بمستودع ذاكرة ومستخدم واحد معروف — المحادثة محمية (ADR-009)."""
    from app.services.auth import (
        AuthService,
        InMemoryAuthRepository,
        hash_password,
    )

    repository = InMemoryAuthRepository()
    repository.create_user(
        email="tester@bayan.local",
        password_hash=hash_password("Test1234"),
        display_name="مختبر بيان",
        tenant_id="test-tenant",
    )
    return AuthService(repository=repository, session_ttl_minutes=60)


@pytest.fixture()
def client() -> TestClient:
    """عميل اختبار مصادق مسبقاً — توكن حقيقي في ترويسة كل طلب.

    المحادثة فشل مغلق منذ ADR-009: بلا هوية = 401، لذا كل اختبارات
    السلوك الوظيفي تمر من هنا؛ واختبارات الحماية نفسها تبني عميلها العاري.
    """
    app.state.auth_service = _build_auth_service()
    with TestClient(app) as test_client:
        login = test_client.post(
            "/api/v1/auth/login",
            json={"email": "tester@bayan.local", "password": "Test1234"},
        )
        assert login.status_code == 200, "دخول عميل الاختبار يجب أن ينجح"
        token = login.json()["token"]
        test_client.headers.update({"Authorization": f"Bearer {token}"})
        yield test_client


@pytest.fixture()
def bare_client() -> TestClient:
    """عميل بلا هوية إطلاقاً — لاختبارات الرفض (401) حصراً."""
    app.state.auth_service = _build_auth_service()
    with TestClient(app) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# قاعدة اختبار pgvector (ADR-008) — جلسة pgserver واحدة أو BAYAN_TEST_DATABASE_URL
# ---------------------------------------------------------------------------

TEST_DATABASE_URL_ENV = "BAYAN_TEST_DATABASE_URL"


def _fresh_test_dsn() -> str:
    import os

    import psycopg

    dsn = os.getenv(TEST_DATABASE_URL_ENV, "").strip()
    if not dsn:
        pgserver = pytest.importorskip(
            "pgserver", reason="اختبارات pgvector تتطلب pgserver أو BAYAN_TEST_DATABASE_URL"
        )
        server = pgserver.get_server("/tmp/bayan-test-pgdata")
        dsn = server.get_uri()
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]

    connection = psycopg.connect(dsn)
    try:
        connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        connection.execute("DROP SCHEMA IF EXISTS bayan_ingestion CASCADE")
        connection.execute("DROP TABLE IF EXISTS bayan_ai_settings")
        connection.execute("DROP TABLE IF EXISTS bayan_agent_instructions")
        connection.commit()
    finally:
        connection.close()
    return dsn


@pytest.fixture()
def pg_dsn() -> str:
    """DSN قاعدة اختبار pgvector حية مع مخطط نظيف قبل كل اختبار."""
    return _fresh_test_dsn()


@pytest.fixture()
def pg_repository(pg_dsn):
    """مستودع الحالة المرجعية في PostgreSQL — مطلوب للبحث الموثق (الوصل المرجعي)."""
    from app.services.ingestion.postgres_repository import PostgresIngestionRepository

    repository = PostgresIngestionRepository(dsn=pg_dsn)
    repository.initialize_schema()
    return repository
