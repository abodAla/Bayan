"""اختبار سلبي فعلي لعزل المؤسسات والتصنيف على فهرس pgvector (ADR-008)."""

import psycopg
import pytest
from psycopg.rows import dict_row

from app.services.ingestion.exceptions import (
    DocumentNotFoundError,
    TenantIsolationError,
    TenantScopeError,
)
from app.services.ingestion.tenant_scope import TenantScope, validate_tenant_id
from tests.test_ingestion.conftest import make_pipeline, write_policy

TENANT_A = "Tenant A"
TENANT_B = "Tenant B"
SHARED_CONTENT = "المادة 1: المحتوى المؤسسي المتطابق لا يجوز أن يعبر حدود المؤسسة."


def _index_two_tenants(tmp_path, pg_dsn, pg_repository):
    write_policy(
        tmp_path,
        name="tenant-a.txt",
        tenant=TENANT_A,
        title="سياسة مشتركة",
        body=SHARED_CONTENT,
    )
    write_policy(
        tmp_path,
        name="tenant-b.txt",
        tenant=TENANT_B,
        title="سياسة مشتركة",
        body=SHARED_CONTENT,
    )
    pipeline = make_pipeline(pg_dsn, pg_repository)
    pipeline.sync_directory(tmp_path)
    return pipeline


def test_actual_search_filter_isolates_identical_content_both_directions(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)

    hits_a = pipeline.search(
        TenantScope.public_only(TENANT_A),
        "المحتوى المؤسسي المتطابق",
        top_k=10,
    )
    hits_b = pipeline.search(
        TenantScope.public_only(TENANT_B),
        "المحتوى المؤسسي المتطابق",
        top_k=10,
    )

    assert hits_a and hits_b
    assert {hit.payload["tenant_id"] for hit in hits_a} == {TENANT_A}
    assert {hit.payload["tenant_id"] for hit in hits_b} == {TENANT_B}
    assert hits_a[0].payload["document_id"] != hits_b[0].payload["document_id"]
    assert hits_a[0].payload["chunk_id"] != hits_b[0].payload["chunk_id"]


def test_cross_tenant_read_and_delete_are_noops(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)
    scope_a = TenantScope.public_only(TENANT_A)
    scope_b = TenantScope.public_only(TENANT_B)
    hit_b = pipeline.search(scope_b, "المحتوى المؤسسي", top_k=1)[0]
    point_b = hit_b.point_id

    # قراءة متجهات مستند مؤسسة أخرى من سياق مؤسسة أ ← لا شيء
    assert pipeline.index.fetch_vectors(scope_a, hit_b.payload["document_id"], [point_b]) == {}
    # حذف نقطة مؤسسة أخرى من سياق مؤسسة أ ← لا صفوف
    assert pipeline.index.delete_points(scope_a, [point_b]) == 0
    assert pipeline.index.count(scope_b) == 1


def test_cross_tenant_withdrawal_cannot_discover_or_remove_document(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)
    scope_a = TenantScope.public_only(TENANT_A)
    scope_b = TenantScope.public_only(TENANT_B)
    hit_b = pipeline.search(scope_b, "المحتوى", top_k=1)[0]

    with pytest.raises(DocumentNotFoundError):
        pipeline.withdraw(scope_a, hit_b.payload["document_id"])
    assert pipeline.index.count(scope_b) == 1


def test_search_and_statistics_without_scope_fail_closed(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)
    vector = pipeline.embedder.embed(["سؤال"])[0]
    with pytest.raises(TenantIsolationError):
        pipeline.index.search(None, vector)  # type: ignore[arg-type]
    with pytest.raises(TenantIsolationError):
        pipeline.index.count(None)  # type: ignore[arg-type]
    with pytest.raises(TenantIsolationError):
        pipeline.search(None, "سؤال")  # type: ignore[arg-type]
    with pytest.raises(TenantScopeError):
        TenantScope.public_only("")


def test_security_classification_filter_is_applied_inside_sql(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    write_policy(
        tmp_path,
        name="public.txt",
        tenant=TENANT_A,
        classification="عام",
        body=SHARED_CONTENT,
    )
    write_policy(
        tmp_path,
        name="internal.txt",
        tenant=TENANT_A,
        classification="داخلي",
        body=SHARED_CONTENT,
    )
    pipeline = make_pipeline(pg_dsn, pg_repository)
    pipeline.sync_directory(tmp_path)

    public_hits = pipeline.search(
        TenantScope.public_only(TENANT_A),
        "المحتوى المؤسسي",
        top_k=10,
    )
    privileged_hits = pipeline.search(
        TenantScope.trusted_all(TENANT_A),
        "المحتوى المؤسسي",
        top_k=10,
    )
    assert {hit.payload["security_level"] for hit in public_hits} == {"عام"}
    assert {hit.payload["security_level"] for hit in privileged_hits} == {"عام", "داخلي"}


def test_index_exposes_no_generic_payload_update_surface(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    """ADR-008: لا يوجد سطح تحديث حمولات عامة أصلاً — الحمولة تُشتق من المرجع.

    في Qdrant كان تحديث الحمولات مسموحاً مع قائمة حقول محمية؛ في pgvector
    الحماية بنيوية: لا واجهة تحديث حمولة، والبحث يبني الحمولة من الجداول
    المرجعية حصراً في كل استعلام.
    """
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)
    index = pipeline.index
    assert not hasattr(index, "update_points_payload")
    assert not hasattr(index, "get_points")


def test_point_row_tampering_cannot_change_returned_payload(
    tmp_path,
    pg_dsn,
    pg_repository,
):
    """العبث المباشر بصف النقطة لا يستطيع تزوير نص النتيجة أو تصنيفها.

    الحقول المحمية سابقاً (النص/التصنيف/الهوية) أصبحت مشتقة من المستودع
    المرجعي في كل بحث — لا يمكن للنقطة أن تدّعي ما يخالف مرجعها.
    """
    pipeline = _index_two_tenants(tmp_path, pg_dsn, pg_repository)
    scope = TenantScope.public_only(TENANT_A)
    original = pipeline.search(scope, "المحتوى المؤسسي", top_k=1)[0]

    # محاولة تزوير فاشلة: فصل النقطة عن مقطعها المرجعي
    with psycopg.connect(pg_dsn, row_factory=dict_row) as connection:
        connection.execute(
            "UPDATE bayan_ingestion.document_points"
            " SET chunk_id = 'forged', indexing_status = 'ready'"
            " WHERE point_id = %s",
            (original.point_id,),
        )
        connection.commit()

    hits = pipeline.search(scope, "المحتوى المؤسسي", top_k=5)
    assert all(hit.payload["content"] == original.payload["content"] for hit in hits)
    assert all(hit.payload["tenant_id"] == TENANT_A for hit in hits)
    assert all(hit.payload["security_level"] == "عام" for hit in hits)


@pytest.mark.parametrize(
    "value",
    [
        "Tenant\u200bA",  # zero width space
        "Tenant\u202eA",  # right-to-left override
        "Tenant\nA",  # سطر جديد داخل الهوية
        "Tenant\x00A",  # محرف تحكم
        "\u200f",  # علامة اتجاه وحيدة
    ],
)
def test_tenant_identity_rejects_invisible_or_control_characters(value):
    with pytest.raises(TenantScopeError):
        validate_tenant_id(value)


def test_tenant_identity_normalizes_nfc_and_whitespace():
    assert validate_tenant_id("  مؤسسة   البيان  ") == "مؤسسة البيان"
    assert validate_tenant_id("Cafe\u0301") == "Café"
    assert validate_tenant_id("جامعة\u00a0صنعاء") == "جامعة صنعاء"
    assert validate_tenant_id(" A ") == "A"



def test_document_id_grants_filter_before_top_k(tmp_path, pg_dsn, pg_repository):
    write_policy(
        tmp_path, name="a.txt", tenant=TENANT_A, title="Allowed",
        body="المادة الأولى: إجراءات الإجازات السنوية للموظفين.",
    )
    write_policy(
        tmp_path, name="b.txt", tenant=TENANT_A, title="Not allowed",
        body="المادة الثانية: الرسوم الدراسية ومواعيد دفع المستحقات.",
    )
    write_policy(
        tmp_path, name="c.txt", tenant=TENANT_B, title="Other tenant",
        body=SHARED_CONTENT,
    )
    pipeline = make_pipeline(pg_dsn, pg_repository)
    pipeline.sync_directory(tmp_path)
    scope_a = TenantScope.public_only(TENANT_A)
    scope_b = TenantScope.public_only(TENANT_B)
    vector = pipeline.embedder.embed(["الرسوم الدراسية ومواعيد دفع المستحقات"])[0]
    candidates = pipeline.index.search(scope_a, vector, top_k=10)
    assert len({hit.payload["document_id"] for hit in candidates}) == 2
    # Grant only the document that is not the highest-ranked unrestricted hit.
    first = candidates[0].payload["document_id"]
    other = next(hit.payload["document_id"] for hit in candidates
                 if hit.payload["document_id"] != first)
    granted = pipeline.index.search(
        scope_a, vector, top_k=1, allowed_document_ids=frozenset({other}),
    )
    assert len(granted) == 1 and granted[0].payload["document_id"] == other
    cross_tenant = pipeline.index.search(scope_b, vector, top_k=1)[0].payload["document_id"]
    assert not pipeline.index.search(
        scope_a, vector, top_k=1, allowed_document_ids=frozenset({cross_tenant}),
    )
    assert not pipeline.index.search(
        scope_a, vector, top_k=1, allowed_document_ids=frozenset(),
    )
