"""اختبارات جاهزية المستودع وعقود Sprint 2 المجمّدة (PR #0).

تضمن هذه الاختبارات عدم حدوث انحراف (drift) بين:
  1) نسخ ملف العروض الذكية المكررة (database/ مقابل backend/database/ لنشر Vercel)
  2) عقد CitationItem في الخلفية (Pydantic) والواجهة الأمامية (TypeScript)
  3) الحقول الدستورية لـ AgentState المطلوبة لتنفيذ Sprint 2 بالتوازي
"""

import re
from pathlib import Path
from typing import get_type_hints

import pydantic
import pytest

from app.agents.state import AgentState
from app.core.events import FinalPayload, sse_event
from app.schemas.chat import (
    AnalysisPayload,
    ChartPayload,
    ChatResponse,
    CitationItem,
    OutlierItem,
    ReportArtifact,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_duplicate_04_views_sql_stays_in_sync():
    """نسختا 04_views.sql (الجذر ونسخة Vercel) يجب أن تبقيا متطابقتين حرفياً."""
    root_views = REPO_ROOT / "database" / "university_demo" / "04_views.sql"
    backend_views = REPO_ROOT / "backend" / "database" / "university_demo" / "04_views.sql"
    assert root_views.exists(), "الملف المرجعي database/university_demo/04_views.sql مفقود"
    assert backend_views.exists(), "نسخة النشر backend/database/university_demo/04_views.sql مفقودة"
    assert root_views.read_text(encoding="utf-8") == backend_views.read_text(encoding="utf-8"), (
        "اختلفت نسختا 04_views.sql — حدّث النسختين معاً لمنع انحراف بيئة النشر"
    )


def test_citation_item_contract_validation():
    """التحقق من قيود نموذج CitationItem الدستوري."""
    item = CitationItem(
        doc_id="reg-01",
        doc_title="لائحة القبول والتسجيل",
        section="المادة 12",
        page=4,
        excerpt="لا يجوز تجاوز نسبة الغياب 25% من مجموع الساعات.",
        score=0.92,
    )
    assert item.doc_title == "لائحة القبول والتسجيل"
    assert item.score == pytest.approx(0.92)

    with pytest.raises(pydantic.ValidationError):
        CitationItem(doc_id="x", doc_title="y", excerpt="z", score=1.5)

    with pytest.raises(pydantic.ValidationError):
        CitationItem(doc_id="x", doc_title="y", excerpt="z", page=0)


def test_citation_item_matches_frontend_typescript_interface():
    """حقول CitationItem في بايثون يجب أن تطابق واجهة TypeScript في frontend/src/types/index.ts."""
    ts_file = REPO_ROOT / "frontend" / "src" / "types" / "index.ts"
    content = ts_file.read_text(encoding="utf-8")
    match = re.search(r"export interface CitationItem\s*\{([^}]+)\}", content)
    assert match, "واجهة CitationItem مفقودة في frontend/src/types/index.ts"
    ts_fields = set(re.findall(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\??\s*:", match.group(1), re.M))
    py_fields = set(CitationItem.model_fields.keys())
    assert ts_fields == py_fields, f"عدم تطابق حقول CitationItem: TS={ts_fields} vs PY={py_fields}"


def test_final_payload_and_chat_response_serialize_citations():
    """الحدث الختامي واستجابة المحادثة يدعمان citations اختيارياً وبالتوافق الخلفي."""
    citation = CitationItem(
        doc_id="03_exams_grades",
        doc_title="لائحة الاختبارات والدرجات",
        section="المادة 5",
        page=2,
        excerpt="الحد الأدنى للنجاح هو 50%.",
        score=0.88,
    )
    frame = sse_event(
        "final",
        FinalPayload(
            conversation_id="c-rag-1",
            answer="الحد الأدنى للنجاح 50%.",
            route="rag_agent",
            agents=["supervisor", "rag_agent"],
            citations=[citation],
        ),
    )
    assert "لائحة الاختبارات والدرجات" in frame
    assert '"citations": [' in frame

    resp = ChatResponse(
        conversation_id="c-rag-1",
        question="ما الحد الأدنى للنجاح؟",
        answer="50%",
        citations=[citation],
    )
    assert len(resp.citations) == 1
    assert resp.citations[0].doc_id == "03_exams_grades"


def test_agent_state_exposes_sprint2_and_sprint3_frozen_keys():
    """AgentState يحتوي كل الحقول الدستورية للعمل المتوازي في Sprint 2 وSprint 3."""
    hints = get_type_hints(AgentState, include_extras=True)
    required_keys = {
        "question",
        "conversation_id",
        "tenant_id",
        "allowed_views",
        "route",
        "route_plan",
        "citations",
        "policy_context",
        "analysis",
        "chart",
        "report",
        "rag_context",
        "agent_trace",
    }
    assert required_keys.issubset(hints.keys())


def test_sprint3_analysis_and_chart_contracts_match_frontend_typescript():
    """عقود Sprint 3 المجمدة متطابقة حرفياً بين بايثون وTypeScript."""
    ts_file = REPO_ROOT / "frontend" / "src" / "types" / "index.ts"
    content = ts_file.read_text(encoding="utf-8")

    for iface_name, model_cls in (
        ("OutlierItem", OutlierItem),
        ("AnalysisPayload", AnalysisPayload),
        ("ChartPayload", ChartPayload),
        ("ReportArtifact", ReportArtifact),
    ):
        match = re.search(rf"export interface {iface_name}\s*\{{([^}}]+)\}}", content)
        assert match, f"واجهة {iface_name} مفقودة في frontend/src/types/index.ts"
        ts_fields = set(re.findall(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\??\s*:", match.group(1), re.M))
        py_fields = set(model_cls.model_fields.keys())
        assert ts_fields == py_fields, (
            f"عدم تطابق حقول {iface_name}: TS={ts_fields} vs PY={py_fields}"
        )


def test_sprint3_final_payload_and_chat_response_serialize_analysis_and_chart():
    """الحدث الختامي واستجابة المحادثة يدعمان analysis وchart اختيارياً وبالتوافق الخلفي."""
    analysis = AnalysisPayload(
        summary="يتركز العدد الأكبر في علوم الحاسوب مع قيمة شاذة في الرسوم.",
        metrics={"mean_outstanding": 1250.5, "max_outstanding": 9800.0},
        outliers=[
            OutlierItem(
                row_label="YU2023001",
                column="outstanding",
                value=9800.0,
                score=3.4,
                reason="يتجاوز الحد الأعلى للمدى الربيعي (IQR)",
            )
        ],
        trend="تصاعدي",
    )
    chart = ChartPayload(
        chart_type="bar",
        title="توزيع المتأخرات حسب البرنامج",
        x_label="البرنامج الأكاديمي",
        y_label="إجمالي المتأخرات",
        labels=["علوم الحاسوب", "المحاسبة"],
        values=[45000.0, 21000.0],
        series_name="المتأخرات",
    )
    frame = sse_event(
        "final",
        FinalPayload(
            conversation_id="c-s3-1",
            answer="تقرير تحليلي جاهز.",
            route="sql_agent",
            agents=["supervisor", "sql_agent", "analyst_agent", "reporter_agent"],
            analysis=analysis,
            chart=chart,
        ),
    )
    assert '"chart_type": "bar"' in frame
    assert '"outliers": [' in frame

    resp = ChatResponse(
        conversation_id="c-s3-1",
        question="حلل توزيع المتأخرات حسب البرنامج",
        answer="تقرير تحليلي جاهز.",
        analysis=analysis,
        chart=chart,
    )
    assert resp.chart is not None and resp.chart.chart_type == "bar"
    assert resp.analysis is not None and len(resp.analysis.outliers) == 1


def test_cloud_deploy_readiness(monkeypatch, pg_dsn, pg_repository):
    """جاهزية النشر بعد ADR-008: pgvector في requirements، PORT في Dockerfile،
    وإعدادات الذكاء قابلة للحفظ والتطبيق وقت التشغيل من قاعدة المنصة."""
    from pathlib import Path

    from app.core.config import get_settings
    from app.services.ai_settings import service as ai_service
    from app.services.ai_settings.models import AISettingsUpdate

    repo_root = Path(__file__).resolve().parents[2]
    dockerfile = (repo_root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert "${PORT:-8000}" in dockerfile

    reqs = (repo_root / "backend" / "requirements.txt").read_text(encoding="utf-8")
    assert "pypdf" in reqs  # قارئ PDF المعلن في /documents/upload
    assert "qdrant" not in reqs.lower()  # ADR-008: لا مخزن متجهات خارجي

    adr = (repo_root / "docs" / "adr" / "ADR-008-unified-ai-and-pgvector.md")
    assert adr.exists(), "يجب توثيق قرار المزوّد الموحّد وpgvector في ADR-008"

    # العقد الحي: الحفظ في bayan_ai_settings ثم التطبيق الفوري على الإعدادات
    import psycopg
    from psycopg.rows import dict_row

    monkeypatch.setattr(ai_service, "_repository", lambda: ai_service.AISettingsRepository(pg_dsn))
    settings = get_settings()
    try:
        view = ai_service.update(
            AISettingsUpdate(rag_score_threshold=0.42, llm_model="readiness-probe"),
            actor="ci",
        )
        assert view.updated_by == "ci"
        assert settings.rag_score_threshold == 0.42
        assert settings.llm_model == "readiness-probe"
        with psycopg.connect(pg_dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT value, updated_by FROM bayan_ai_settings WHERE key = %s",
                ("rag_score_threshold",),
            ).fetchone()
        assert row["value"] == "0.42" and row["updated_by"] == "ci"
    finally:
        ai_service.reset_runtime_overrides()

