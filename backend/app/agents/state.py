"""حالة الوكلاء المشتركة — العمود الفقري لتدفق البيانات في مخطط LangGraph.

كل وكيل يقرأ حقولاً ويكتب حقولاً، والـ Supervisor يقرأ الجميع ليقرر المسار.
التصميم وفق الفصول الثلاثة الأولى والرابع من وثيقة مشروع التخرج.
"""

import operator
from typing import Annotated, Any, TypedDict

from app.agents.contracts import AuthorizationContext, DatasetMeta, Intent, OutputFormat
from app.schemas.analytics import AnalysisPayload, ResultStatus, WarningItem
from app.schemas.chat import ReportPayload


class AgentState(TypedDict, total=False):
    """الحالة المشتركة التي تنتقل بين عقد المخطط.

    الحقول الأساسية:
      question          — سؤال المستخدم العربي (بعد التطبيع العربي لاحقاً)
      conversation_id   — معرّف المحادثة (لربط الذاكرة)
      history           — سياق المحادثة السابق [{role, content}] — يقرؤه المشرف
                          لفهم الإحالات والضمائر في الأسئلة التالية
      tenant_id         — معرّف المؤسسة المعتمد لفلترة العروض الذكية وQdrant (Sprint 2)
      route             — قرار الـ Supervisor الحالي: sql_agent / rag_agent / ...
      route_plan        — خطة التوجيه متعددة الخطوات (مثل ["rag_agent", "sql_agent"])
      sql_query         — استعلام SQL الذي ولّده وكيل SQL
      query_results     — نتائج التنفيذ (صفوف + أعمدة + عدد)
      rows_truncated    — هل قُطعت النتائج عند سقف صفوف التنفيذ؟ (يشغل شارة الاقتصاص في الواجهة)
      rag_context       — المقاطع النصية المسترجعة من Qdrant (لوائح/سياسات)
      citations         — الاستشهادات المهيكلة وفق CitationItem (Sprint 2 — إلحاقي)
      policy_context    — المعيار المستخرج من اللوائح لتمريره شرطياً في النمط الهجين (RAG -> SQL)
      answer            — الإجابة النهائية المجمّعة
      agent_trace       — أثر التنفيذ (للواجهة والقياس والتصحيح)
      error             — خطأ إن وقع (تُستخدم لفرع الإصلاح الذاتي)

    ملاحظة مهمة: الحقول القائمة (مثل agent_trace وrag_context وcitations) تستخدم
    reducer الدمج (Annotated[..., operator.add]) — فكل عقدة تضيف إلى القائمة بدل
    استبدالها، وهذا ما يجمع أثر الوكلاء ومصادرهم عبر السلسلة كاملة.
    """

    question: str
    conversation_id: str
    history: list[dict[str, str]]
    tenant_id: str
    route: str
    route_plan: list[str]
    sql_query: str
    query_results: list[dict[str, Any]]
    rows_truncated: bool
    rag_context: Annotated[list[str], operator.add]
    citations: Annotated[list[dict[str, Any]], operator.add]
    policy_context: str
    answer: str
    agent_trace: Annotated[list[dict[str, Any]], operator.add]
    error: str

    # Optional Sprint 3 contracts (ADR-009 proposal). No new routing is activated here.
    # authorization_context is server-only; never serialize or checkpoint it.
    authorization_context: AuthorizationContext
    request_id: str
    resolved_question: str  # user-wording context for a fresh retrieval, not stored facts
    intent: Intent
    output_format: OutputFormat
    data_metadata: DatasetMeta
    analysis: AnalysisPayload | None
    report: ReportPayload | None
    warnings: Annotated[list[WarningItem], operator.add]
    result_status: ResultStatus
    result_id: str


# ملاحظة العقد: عناصر agent_trace تتبع بنية AgentTraceEntry في app/schemas/chat.py
# (agent, note, status, sql, rows_count, duration_ms) — مصدر الحقيقة للبث والواجهة.
# وعناصر citations تتبع بنية CitationItem في app/schemas/chat.py
# (doc_id, doc_title, section, page, excerpt, score).
