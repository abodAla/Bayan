"""مخططات Pydantic لطلبات واستجابات المحادثة."""

import datetime
import decimal
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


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
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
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


class OutlierItem(BaseModel):
    """عنصر قيمة شاذة مكتشفة إحصائياً في نتائج الاستعلام (عقد Sprint 3 — FR-22 / UC-03)."""

    row_label: str = Field(min_length=1, description="وصف الصف أو الكيان الحامل للقيمة الشاذة")
    column: str = Field(min_length=1, description="اسم العمود الرقمي محل الشذوذ")
    value: float = Field(description="القيمة الرقمية المرصودة")
    score: float | None = Field(
        default=None,
        description="معامل الانحراف الإحصائي (IQR أو Z-score) إن حُسب",
    )
    reason: str = Field(default="", description="تفسير عربي موجز لسبب اعتبار القيمة شاذة")


class AnalysisPayload(BaseModel):
    """مخرجات وكيل المحلل الإحصائية (عقد Sprint 3 المجمد — ADR-011 / UC-03 / FR-21..22).

    ينتجه analyst_agent من query_results حصراً دون استحداث بيانات، ويستهلكه
    reporter_agent لصياغة التقرير النهائي ونقطتا ChatResponse وSSE (حدث final).
    """

    summary: str = Field(default="", description="قراءة تحليلية عربية موجزة للنتائج والاتجاهات")
    metrics: dict[str, float | int | str] = Field(
        default_factory=dict,
        description="مؤشرات إحصائية محسوبة (مجموع، متوسط، وسيط، أعلى، أدنى، ...)",
    )
    outliers: list[OutlierItem] = Field(
        default_factory=list,
        description="قائمة القيم الشاذة المكتشفة لتنبيه المستخدم (FR-22)",
    )
    trend: str | None = Field(
        default=None,
        description="الاتجاه العام إن وُجدت سلسلة زمنية أو دفعات (تصاعدي / تنازلي / مستقر)",
    )


class ChartPayload(BaseModel):
    """مواصفة الرسم البياني المشتقة من النتائج (عقد Sprint 3 المجمد — ADR-011 / FR-23, FR-25).

    أنواع الرسم المعتمدة وفق الفصل الرابع من الوثيقة:
      - bar     : شريطي للمقارنات الفئوية
      - line    : خطي للسلاسل الزمنية والدفعات
      - pie     : دائري لنسب التوزيع من كل
      - scatter : مبعثر للعلاقة بين متغيرين رقميين
    """

    chart_type: Literal["bar", "line", "pie", "scatter"] = Field(
        description="نوع الرسم البياني الأنسب لشكل البيانات"
    )
    title: str = Field(min_length=1, description="عنوان عربي واضح للرسم البياني")
    x_label: str = Field(default="", description="تسمية المحور الأفقي بالعربية")
    y_label: str = Field(default="", description="تسمية المحور الرأسي بالعربية")
    labels: list[str] = Field(
        default_factory=list,
        description="تسميات الفئات أو النقاط الزمنية بترتيب العرض",
    )
    values: list[float] = Field(
        default_factory=list,
        description="القيم الرقمية المقابلة لكل تسمية بنفس الترتيب",
    )
    series_name: str = Field(default="", description="اسم السلسلة الرقمية المعروضة")


class ReportArtifact(BaseModel):
    """ملف تقرير رسمي جاهز للتنزيل ينتجه وكيل التقارير (عقد Sprint 3 — UC-03 / FR-23, FR-24).

    يدعم إخراج التقرير الرسمي المنسق مسبقاً بترويسة وشعار وتذييل المؤسسة بصيغة Word (.docx)
    أو الصيغ المساندة (PDF / Excel / CSV) مع رابط تنزيل محمي بالجلسة عبر /api/v1/reports.
    """

    report_id: str = Field(min_length=1, description="معرّف التقرير الفريد للتنزيل والتدقيق")
    title: str = Field(min_length=1, description="عنوان التقرير الرسمي بالعربية")
    filename: str = Field(
        min_length=1,
        description="اسم الملف المقترح عند التنزيل (مثل report.docx)",
    )
    format: Literal["docx", "pdf", "xlsx", "csv"] = Field(
        default="docx",
        description="صيغة ملف التقرير الرسمي (افتراضياً Word docx)",
    )
    download_url: str = Field(
        min_length=1,
        description="مسار التنزيل المحمي (مثال: /api/v1/reports/{report_id}/download)",
    )


class ChatResponse(BaseModel):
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
    analysis: AnalysisPayload | None = Field(
        default=None,
        description="ملخص التحليل الإحصائي والقيم الشاذة إن شارك وكيل المحلل (Sprint 3)",
    )
    chart: ChartPayload | None = Field(
        default=None,
        description="مواصفة الرسم البياني المقترح إن وُجدت بيانات تجميعية مناسبة (Sprint 3)",
    )
    report: ReportArtifact | None = Field(
        default=None,
        description="ملف التقرير الرسمي المولَّد (Word/PDF/...) الجاهز للتنزيل عند طلب تقرير رسمي",
    )
