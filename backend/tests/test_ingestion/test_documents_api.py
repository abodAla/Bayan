"""عقد راوتر المستندات مستقلاً عن تسجيله في الموجّه المشترك."""

import sys
from types import ModuleType

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import documents
from app.services.auth import AuthService, InMemoryAuthRepository
from app.services.ingestion.extractors import DOCX_MEDIA_TYPE, PDF_MEDIA_TYPE
from app.services.ingestion.tenant_scope import TenantScope
from tests.test_ingestion.conftest import make_docx, make_pdf, make_pipeline, write_policy

BASE = "/api/v1/documents"
TENANT_A = "tenant-a"


def _repository():
    from app.services.ingestion.postgres_repository import PostgresIngestionRepository

    return PostgresIngestionRepository(dsn=documents.default_state_repository()._dsn)
TENANT_B = "tenant-b"
TXT = "المادة 1: هذه لائحة مرفوعة للاختبار.".encode()


class _TestAuthRepository(InMemoryAuthRepository):
    def find_valid_session(self, token):
        session = super().find_valid_session(token)
        if session and session["email"] == "reader@example.test":
            return {**session, "roles": ["onboarding_operator"]}
        return session


@pytest.fixture()
def documents_api(monkeypatch, tmp_path, pg_dsn, pg_repository):
    monkeypatch.setattr(
        documents,
        "default_state_repository",
        lambda: pg_repository,
    )
    monkeypatch.setattr(
        documents,
        "build_persistent_pipeline",
        lambda repo: make_pipeline(pg_dsn, repo),
    )
    auth_repository = _TestAuthRepository()
    app = FastAPI()
    app.state.auth_service = AuthService(repository=auth_repository)
    app.include_router(documents.router, prefix="/api/v1")

    headers = {}
    for name, tenant in [
        ("a", TENANT_A),
        ("b", TENANT_B),
        ("reader", TENANT_A),
        ("alias", TENANT_A),
    ]:
        user = auth_repository.create_user(
            email=f"{name}@example.test",
            password_hash="unused",
            display_name=name,
            tenant_id=tenant,
        )
        session = auth_repository.create_session(
            user_id=user["user_id"],
            tenant_id=tenant,
            ttl_minutes=30,
        )
        if name == "alias":
            # Simulate a malformed persisted session without relaxing issuance.
            auth_repository._sessions[session["token"]]["tenant_id"] = f" {tenant}"
        headers[name] = {"Authorization": f"Bearer {session['token']}"}

    with TestClient(app) as client:
        yield client, headers, None


@pytest.mark.parametrize(
    "method,suffix",
    [("GET", ""), ("POST", "/upload"), ("DELETE", "/" + "0" * 64)],
)
def test_documents_reject_missing_and_invalid_tokens(documents_api, method, suffix):
    client, _, state_db = documents_api
    for headers in [{"X-Bayan-Tenant-ID": TENANT_A}, {"Authorization": "Bearer invalid"}]:
        result = client.request(method, BASE + suffix, headers=headers)
        assert result.status_code == 401
        assert result.json()["detail"]["code"] == "identity_required"


def test_isolated_openapi_defines_documents_operations_and_schemas(documents_api):
    client, _, _ = documents_api
    schema = client.get("/openapi.json").json()
    paths = {path: set(methods) for path, methods in schema["paths"].items()}
    assert paths == {BASE: {"get"}, f"{BASE}/upload": {"post"}, f"{BASE}/{{doc_id}}": {"delete"}}
    listing = schema["paths"][BASE]["get"]
    upload = schema["paths"][f"{BASE}/upload"]["post"]
    deletion = schema["paths"][f"{BASE}/{{doc_id}}"]["delete"]
    assert len({op["operationId"] for op in (listing, upload, deletion)}) == 3
    (filename,) = (p for p in upload["parameters"] if p["name"] == "filename")
    assert filename["in"] == "query" and filename["required"]
    assert upload["requestBody"]["required"]
    for media_type in ("text/plain", "application/octet-stream", DOCX_MEDIA_TYPE, PDF_MEDIA_TYPE):
        assert upload["requestBody"]["content"][media_type]["schema"]["format"] == "binary"
    summary = "#/components/schemas/DocumentSummary"
    assert listing["responses"]["200"]["content"]["application/json"]["schema"]["items"] == {
        "$ref": summary,
    }
    assert upload["responses"]["201"]["content"]["application/json"]["schema"] == {"$ref": summary}
    assert "content" not in deletion["responses"]["204"]

    validation_ref = {"$ref": "#/components/schemas/HTTPValidationError"}
    upload_error = upload["responses"]["422"]["content"]["application/json"]["schema"]
    assert validation_ref in upload_error["anyOf"]
    assert any(
        variant.get("properties", {}).get("detail") == {"type": "string"}
        for variant in upload_error["anyOf"]
    )
    assert deletion["responses"]["422"]["content"]["application/json"]["schema"] == validation_ref
    validation = schema["components"]["schemas"]["HTTPValidationError"]
    assert validation["properties"]["detail"]["type"] == "array"


def _upload(
    client,
    headers,
    *,
    name="لائحة.txt",
    content=TXT,
    media_type="text/plain",
    params=None,
):
    query = {"filename": name, "tenant_id": TENANT_B, **(params or {})}
    return client.post(
        BASE + "/upload",
        params=query,
        content=content,
        headers={**headers, "Content-Type": media_type},
    )


def test_upload_list_and_delete_isolate_same_file_uploaded_by_two_tenants(
    documents_api,
    pg_dsn,
):
    client, headers, _state = documents_api
    content = "المستأجر: tenant-b\nالتصنيف: عام\n".encode() + TXT

    response_a = _upload(client, headers["a"], content=content)
    response_b = _upload(client, headers["b"], content=content)
    assert response_a.status_code == response_b.status_code == 201
    a, b = response_a.json(), response_b.json()
    assert a["tenant_id"] == TENANT_A and b["tenant_id"] == TENANT_B
    # الافتراض الرسمي للرفع: عام — قابل للاسترجاع في المحادثة (ADR-008)
    assert a["security_level"] == b["security_level"] == "عام"
    assert a["document_id"] != b["document_id"]
    assert a["status"] == b["status"] == "indexed"
    assert a["indexed_at"] and a["chunk_count"] > 0
    assert not {"source_path", "content", "chunks"}.intersection(a)
    assert _upload(client, headers["a"], content=content).json() == a

    assert client.get(BASE, headers=headers["a"]).json() == [a]
    matching = {**headers["a"], "X-Bayan-Tenant-ID": TENANT_A}
    assert client.get(BASE, headers=matching).json() == [a]
    assert client.get(BASE, headers=headers["b"]).json() == [b]
    conflict = {**headers["a"], "X-Bayan-Tenant-ID": TENANT_B}
    assert client.get(BASE, headers=conflict).status_code == 403
    assert _upload(client, conflict).status_code == 403
    # Reject the malformed session at authentication, before document access.
    alias = client.get(BASE, headers=headers["alias"])
    assert alias.status_code == 401
    assert alias.json()["detail"]["code"] == "identity_required"

    index = make_pipeline(pg_dsn, _repository()).index
    scope_a, scope_b = TenantScope.trusted_all(TENANT_A), TenantScope.trusted_all(TENANT_B)
    url = BASE + "/" + a["document_id"]
    assert client.delete(url, headers=conflict).status_code == 403
    assert client.delete(url, headers=headers["b"]).status_code == 404
    assert index.count(scope_a) == a["chunk_count"]
    assert index.count(scope_b) == b["chunk_count"]

    withdrawn = client.delete(url, headers=headers["a"])
    assert withdrawn.status_code == 204 and withdrawn.content == b""
    assert client.get(BASE, headers=headers["a"]).json() == []
    assert client.delete(url, headers=headers["a"]).status_code == 404
    assert index.count(scope_a) == 0
    assert index.count(scope_b) == b["chunk_count"]
    assert client.get(BASE, headers=headers["b"]).json() == [b]


def test_upload_requires_explicit_internal_level_and_public_default_is_retrievable(
    documents_api,
):
    """التصنيف الافتراضي عام (يستجيب في المحادثة)، وداخلي اختيار صريح فقط."""
    client, headers, _ = documents_api
    public = _upload(client, headers["a"])
    internal = _upload(
        client, headers["a"], name="لائحة داخلية.txt", params={"security_level": "داخلي"}
    )
    assert public.json()["security_level"] == "عام"
    assert internal.status_code == 201
    assert internal.json()["security_level"] == "داخلي"

    invalid = _upload(
        client, headers["a"], name="سري.txt", params={"security_level": "سري"}
    )
    assert invalid.status_code == 422


def test_non_admin_reads_only_public_and_cannot_manage(
    documents_api,
    pg_dsn,
    tmp_path,
):
    client, headers, _state = documents_api
    pipeline = make_pipeline(pg_dsn, _repository())
    for level, filename in [("عام", "public.txt"), ("داخلي", "staff.txt"), ("سري", "secret.txt")]:
        path = write_policy(tmp_path, name=filename, tenant=TENANT_A, classification=level)
        pipeline.ingest_path(path, source_root=tmp_path)

    (public,) = client.get(BASE, headers=headers["reader"]).json()
    assert public["security_level"] == "عام"
    admin_list = client.get(BASE, headers=headers["a"]).json()
    assert {item["security_level"] for item in admin_list} == {"عام", "داخلي"}
    assert _upload(client, headers["reader"]).status_code == 403
    denied = client.delete(
        f"{BASE}/{public['document_id']}",
        headers={**headers["reader"], "X-Bayan-Permissions": "platform_admin"},
    )
    assert denied.status_code == 403
    assert client.get(BASE, headers=headers["reader"]).json() == [public]

    all_documents = pipeline.repository.list_documents(TenantScope.trusted_all(TENANT_A))
    (secret,) = (item for item in all_documents if item.security_level == "سري")
    assert client.delete(f"{BASE}/{secret.document_id}", headers=headers["a"]).status_code == 404


@pytest.mark.parametrize(
    "name,content,media_type,expected",
    [
        ("../private.txt", TXT, "text/plain", 422),
        ("file.docx", TXT, "application/octet-stream", 415),
        ("file.txt", b"\xff", "text/plain", 422),
        ("file.txt", b"  ", "text/plain", 422),
        ("file.txt", b"x\x00", "text/plain", 422),
        ("file.txt", TXT, "multipart/form-data", 415),
    ],
)
def test_upload_rejects_invalid_files_before_touching_storage(
    documents_api,
    name,
    content,
    media_type,
    expected,
):
    client, headers, _state = documents_api
    result = _upload(client, headers["a"], name=name, content=content, media_type=media_type)
    assert result.status_code == expected
    assert isinstance(result.json()["detail"], str)
    assert client.get(BASE, headers=headers["a"]).json() == []


def test_invalid_parameters_keep_fastapi_validation_errors(documents_api):
    client, headers, _state = documents_api
    missing_name = client.post(f"{BASE}/upload", headers=headers["a"], content=TXT)
    bad_document_id = client.delete(f"{BASE}/not-an-id", headers=headers["a"])
    assert missing_name.status_code == bad_document_id.status_code == 422
    assert missing_name.json()["detail"][0]["loc"] == ["query", "filename"]
    assert bad_document_id.json()["detail"][0]["loc"] == ["path", "doc_id"]
    assert client.get(BASE, headers=headers["a"]).json() == []


def test_upload_bounds_stream_without_content_length(documents_api, monkeypatch):
    client, headers, _state = documents_api
    monkeypatch.setattr(documents, "MAX_TXT_BYTES", 64)
    response = _upload(client, headers["a"], content=iter([b"x" * 64, b"y"]))
    assert response.status_code == 413
    assert client.get(BASE, headers=headers["a"]).json() == []


@pytest.mark.parametrize(
    ("filename", "media_type", "content_factory", "expected"),
    [
        ("لائحة.docx", DOCX_MEDIA_TYPE, make_docx, "وثيقة عربية"),
        ("لائحة.pdf", PDF_MEDIA_TYPE, make_pdf, "لائحة"),
    ],
)
def test_authorized_optional_upload_indexes_only_extracted_text(
    documents_api, filename, media_type, content_factory, expected, request
):
    if media_type == PDF_MEDIA_TYPE:
        request.getfixturevalue("pdf_reader")
    client, headers, _state = documents_api
    kwargs = {"name": filename, "content": content_factory(), "media_type": media_type}
    assert _upload(client, headers["reader"], **kwargs).status_code == 403
    response = _upload(client, headers["a"], **kwargs)
    assert response.status_code == 201
    result = response.json()
    assert result["tenant_id"] == TENANT_A and result["security_level"] == "عام"
    state = _repository().get(TENANT_A, result["document_id"])
    assert state is not None and any(expected in chunk.content for chunk in state.chunks)


def test_media_type_must_match_extension_before_touching_storage(documents_api):
    client, headers, _state = documents_api
    assert _upload(client, headers["a"], name="file.docx", content=make_docx()).status_code == 415
    assert client.get(BASE, headers=headers["a"]).json() == []


def test_image_only_pdf_is_rejected_before_touching_storage(documents_api, pdf_reader):
    client, headers, _state = documents_api
    scan = _upload(
        client, headers["a"], name="scan.pdf", content=make_pdf(image_only=True),
        media_type=PDF_MEDIA_TYPE,
    )
    assert scan.status_code == 422 and "OCR" in scan.json()["detail"]
    assert client.get(BASE, headers=headers["a"]).json() == []


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "incompatible"])
def test_pdf_without_compatible_reader_returns_415(documents_api, monkeypatch, installed):
    client, headers, _state = documents_api
    module = ModuleType("pypdf") if installed else None
    monkeypatch.setitem(sys.modules, "pypdf", module)
    result = _upload(
        client, headers["a"], name="file.pdf", content=make_pdf(), media_type=PDF_MEDIA_TYPE
    )
    assert result.status_code == 415 and "غير متاح" in result.json()["detail"]
    assert client.get(BASE, headers=headers["a"]).json() == []


def test_failed_activation_is_not_reported_as_indexed(documents_api, monkeypatch):
    from app.services.ingestion.exceptions import VectorStoreError

    client, headers, _ = documents_api
    original_build = documents.build_persistent_pipeline

    def failing_build(repo):
        pipeline = original_build(repo)
        def fail_activation(*_args, **_kwargs):
            raise VectorStoreError("synthetic upstream detail")

        monkeypatch.setattr(pipeline.index, "activate_generation", fail_activation)
        return pipeline

    monkeypatch.setattr(documents, "build_persistent_pipeline", failing_build)
    failed = _upload(client, headers["a"])
    assert failed.status_code == 503
    assert "synthetic upstream detail" not in failed.text

    (pending,) = client.get(BASE, headers=headers["a"]).json()
    assert pending["status"] == "indexing" and pending["indexed_at"] is None
    monkeypatch.setattr(documents, "build_persistent_pipeline", original_build)
    retry = _upload(client, headers["a"])
    assert retry.status_code == 201
    assert retry.json()["document_id"] == pending["document_id"]
    assert retry.json()["status"] == "indexed"
