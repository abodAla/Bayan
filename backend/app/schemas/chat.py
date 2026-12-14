"""مخططات Pydantic لطلبات واستجابات المحادثة."""

import datetime
import decimal
import math
import uuid
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from app.schemas.analytics import (
    AnalysisPayload,
    ChartPayload,
    ContractModel,
    MetricItem,
    ResultStatus,
    Text,
    WarningItem,
    ensure_unique_ids,
)


class ChatTurn(BaseModel):
    """دور واحد من سياق المحادثة السابق — يرسله العميل ليفهم المشرف الإحالات."""

    role: Literal["user", "assistant"] = Field(description="قائل الدور")
    content: str = Field(min_length=1, max_length=4000, description="نص الدور")


class ChatRequest(BaseModel):
    """طلب محادثة وارد من المستخدم."""

    question: str = Field(
        ...,
        min_length=2,
        max_length=2000,
        description="السؤال بالعربية (فصحى أو عامية)",
        examples=["كم عدد الطلاب المتخرجين هذا العام؟"],
    )
    conversation_id: str | None = Field(
        default=None,
        description="معرّف المحادثة إن كانت متابعة لحوار سابق",
    )
    history: list[ChatTurn] = Field(
        default_factory=list,
        max_length=10,
        description="آخر أدوار المحادثة السابقة (بترتيبها) لفهم الإحالات والضمائر",
    )


class AgentTraceEntry(BaseModel):
    """عنصر واحد من أثر تنفيذ السؤال عبر الوكلاء.

    هذا عقد مشترك دستوري: تنتجه كل عقدة في المخطط وتستهلكه:
      - نقطة البث SSE (تحوّله إلى حدث agent_end)
      - واجهة الاختبار الموحدة (تبني منه بطاقات أثر الوكلاء)
      - اختبارات القبول (تتحقق من الوكلاء المشاركين ومخرجاتهم)
    """

    agent: str = Field(description="اسم الوكيل (supervisor / sql_agent / ...)")
    note: str = Field(default="", description="ملاحظة موجزة عما فعله الوكيل")
    status: str = Field(default="done", description="done / failed / skipped")
    sql: str | None = Field(default=None, description="استعلام SQL إن وُلّد")
    rows_count: int | None = Field(default=None, description="عدد صفوف النتيجة إن نُفّذ")
    duration_ms: int | None = Field(default=None, description="مدة تنفيذ الوكيل بالمللي ثانية")


class CitationItem(BaseModel):
    """مصدر مرجعي واحد مسترجع من اللوائح والمستندات (عقد دستوري — Sprint 2).

    تنتجه عقدة وكيل الاسترجاع (rag_agent) وتستهلكه:
      - نقطة البث SSE (ضمن حدث final)
      - استجابة المحادثة العادية ChatResponse
      - مكون CitationsList في واجهة Next.js
      - مشغّل تقييم الأمانة run_rag_faithfulness.py
    """

    doc_id: str = Field(min_length=1, description="معرّف المستند الفريد")
    doc_title: str = Field(min_length=1, description="اسم اللائحة أو المستند")
    section: str | None = Field(default=None, description="المادة أو القسم داخل المستند")
    page: int | None = Field(default=None, ge=1, description="رقم الصفحة إن وُجد")
    excerpt: str = Field(min_length=1, description="المقطع النصي المقتبس الداعم للإجابة")
    score: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="درجة التطابق الدلالي بين السؤال والمقطع (0..1)",
    )


# سقف عرض الجدول في الواجهات — مستقل عن سقف تنفيذ الاستعلام (شأن وكيل SQL)
TABLE_DISPLAY_MAX_ROWS = 50


def _json_safe(value: Any) -> Any:
    """تحويل قيمة قاعدة بيانات إلى قيمة JSON آمنة للبث والعرض."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return None
        converted = float(value)
        return converted if math.isfinite(converted) else None
    if isinstance(value, uuid.UUID | bytes | bytearray):
        return str(value)
    return str(value)


class TablePayload(BaseModel):
    """جدول نتائج صالح للعرض — عقد مشترك بين SSE (حدث final) وChatResponse.

    يعاد في الحدث الختامي للبث وفي استجابة المحادثة العادية معاً —
    نوع واحد، مستهلكان (نفس مبدأ ADR-003).
    """

    columns: list[str] = Field(default_factory=list, description="أسماء الأعمدة بترتيب العرض")
    rows: list[list[Any]] = Field(
        default_factory=list,
        description="قيم الصفوف بترتيب الأعمدة نفسه (قيم JSON آمنة)",
    )
    truncated: bool = Field(
        default=False,
        description="هل قُطعت النتيجة عند سقف الصفوف (تنفيذًا أو عرضًا)؟",
    )

    @classmethod
    def from_results(
        cls,
        results: list[dict[str, Any]],
        truncated: bool = False,
        max_rows: int = TABLE_DISPLAY_MAX_ROWS,
    ) -> "TablePayload":
        """بناء الجدول من نتائج الاستعلام (قائمة صفوف قاموسية).

        - الأعمدة من مفاتيح الصف الأول بترتيبها.
        - القيم تُحوَّل إلى قيم JSON آمنة.
        - يُقص العرض عند max_rows صفاً (سقف العرض فقط — سقف التنفيذ شأن الوكيل).
        """
        if not results:
            return cls(columns=[], rows=[], truncated=truncated)
        columns = list(results[0].keys())
        shown = results[:max_rows]
        rows = [[_json_safe(row.get(column)) for column in columns] for row in shown]
        display_truncated = truncated or len(results) > len(shown)
        return cls(columns=columns, rows=rows, truncated=display_truncated)


class ReportSection(ContractModel):
    title: Text
    text: Text


class ReportPayload(ContractModel):
    report_id: Text | None = None
    title: Text
    summary: Text
    period: Text | None = None
    sections: list[ReportSection] = Field(default_factory=list)
    metrics: list[MetricItem] = Field(default_factory=list)
    tables: list[TablePayload] = Field(default_factory=list)
    charts: list[ChartPayload] = Field(default_factory=list)
    citations: list[CitationItem] = Field(default_factory=list)
    warnings: list[WarningItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        ensure_unique_ids(self.metrics)
        ensure_unique_ids(self.charts)
        return self


class ResultFields(BaseModel):
    """Additive Sprint 3 fields shared by REST and SSE.

    None means the legacy execution path did not yet produce a status.
    The new orchestrator will explicitly classify completed results.
    """

    result_status: ResultStatus | None = None
    analysis: AnalysisPayload | None = None
    report: ReportPayload | None = None
    warnings: list[WarningItem] = Field(default_factory=list)
    result_id: Text | None = None

    @model_validator(mode="after")
    def validate_partial_result(self) -> Self:
        if self.result_status == "partial" and not self.warnings:
            raise ValueError("Partial results require a warning")
        return self


class ChatResponse(ResultFields):
    """استجابة المحادثة النهائية."""

    conversation_id: str
    question: str
    answer: str = Field(description="الإجابة النهائية بالعربية")
    route: str = Field(default="", description="المسار الذي اختاره الـ Supervisor")
    agent_trace: list[AgentTraceEntry] = Field(
        default_factory=list,
        description="سلسلة الوكلاء الذين شاركوا في الإجابة",
    )
    table: TablePayload | None = Field(
        default=None,
        description="جدول نتائج الاستعلام إن وُجد — للعرض في الواجهات",
    )
    citations: list[CitationItem] = Field(
        default_factory=list,
        description="المصادر المرجعية الموثّقة إن وُجدت (مسار RAG) — للعرض في الواجهات",
    )
