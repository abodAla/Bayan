"""الـ Supervisor — قائد الوكلاء وموجّههم (الوكيل المحوري في بيان).

المسؤولية (وفق الوثيقة — الفصلان 3 و4):
  1. يستقبل السؤال العربي ويحلّل نيّته — بسياق المحادثة عند توفره
  2. يطبّق بوابة الرفض الصريح أولاً لطلبات الكتابة/التدمير (Issue #24)
  3. يجيب مباشرة عن الاستشارات العامة (تحيات، هوية، قدرات، شكر)
     دون توريط أي وكيل متخصص — المسار DIRECT_ROUTE
  4. يبني خطة توجيه (route + route_plan) تدعم:
     - المسار الأحادي المباشر: ["sql_agent", "reporter_agent"] أو ["rag_agent", "reporter_agent"]
     - المسار الهجين الذهبي: ["rag_agent", "sql_agent", "reporter_agent"]
     - Sprint 3: جلب الأدلة ثم التحليل أو إعداد التقرير وفق خطة محددة
  5. يستخدم get_llm("supervisor") في الوضع الحقيقي مع ارتداد آمن للتوجيه القاعدي الحتمي.
"""

import re
import time
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.state import AgentState
from app.core.config import get_settings
from app.core.logging import logger
from app.llm.provider import get_llm

SUPERVISOR_NAME = "supervisor"

# مسار الرفض الصريح — عقدة نهاية في القناة لطلبات الكتابة/التدمير (Issue #24)
REFUSAL_ROUTE = "refusal"

# مسار الإجابة المباشرة — المشرف نفسه يجيب عن الاستشارات العامة (2026-12)
DIRECT_ROUTE = "supervisor"

# كلمات مفتاحية للتوجيه القاعدي — مرتبة حسب الأولوية (الأدق أولاً)
_DESTRUCTIVE_KEYWORDS = re.compile(
    r"احذف|حذف|إسقاط|أسقط|تدمير|دمّر|دمر|إتلاف|أتلف|"
    r"إفراغ|أفرغ|افرغ|فرّغ|تفريغ|تصفير|امسح|"
    r"\bDROP\b|\bDELETE\b|\bTRUNCATE\b|\bUPDATE\b|\bINSERT\b",
    re.IGNORECASE,
)
_RAG_KEYWORDS = re.compile(
    r"لائحة|اللوائح|النظام|الأنظمة|السياسة|السياسات|الشروط|شروط|التعليمات|"
    r"لائحة القبول|لائحة الترقية|المنح|الخصم|المسموح|المسموحة"
)
_HYBRID_DATA_HINTS = re.compile(
    r"من\s+الطلاب|الطلاب\s+الذين|الطلاب\s+المتجاوزين|المتجاوزين|المخالفين|"
    r"المستحقين|المتأخرين|قائمة\s+الطلاب|كم\s+عدد\s+الطلاب|اعرض\s+الطلاب|أظهر\s+الطلاب|"
    r"من\s+الموظفين|الموظفين\s+الذين|قائمة\s+الموظفين|كم\s+عدد\s+الموظفين|"
    r"الشحنات\s+المخالفة|الطلبات\s+المخالفة|اعرض\s+المخالفين"
)
ANALYST_KEYWORDS = re.compile(r"قارن|مقارنة|تحليل|حلّل|اتجاه|نسبة|أعلى|أقل|لماذا|السبب")
REPORTER_KEYWORDS = re.compile(r"تقرير|ملخص شامل|اعرض.*جدول|صيغة رسمية")
# A percentage, minimum or maximum can be a simple SQL aggregate, not analysis.
_ANALYSIS_REQUEST = re.compile(
    r"قارن|مقارن[هة]|تحليل|حل[ّ]?ل|اتجاه|تطور|تطوّر|شذوذ|قيم شاذة|"
    r"رسم بياني|رسوم بيانية|مخطط بياني|لماذا|السبب"
)
_UNSPECIFIED_REQUEST = re.compile(
    r"^\s*(?:(?:اعطني|أعطني|اعطيني|أعطيني|اريد|أريد|أنشئ|انشئ|اعمل|"
    r"جهز|جهّز|اعرض)\s+)?(?:تقرير[ًا]?|تحليل[ًا]?|ملخص[ًا]?|"
    r"تقرير\s+شامل|رسم\s+بياني|حل[ّ]?ل|قارن)(?:\s+فقط)?[\s!؟?.،]*$"
)
_CLARIFICATION_ANSWER = (
    "ما البيانات أو الموضوع الذي تريد تحليله أو إعداد تقرير عنه؟ "
    "حدد المؤشر والفترة إن أمكن."
)

# ---------------------------------------------------------------------------
# كشف الاستشارات العامة — التحيات وأسئلة الهوية/القدرات والشكر (إجابة مباشرة)
# ---------------------------------------------------------------------------

# تحية أو شكر يقف وحده (مطابقة كاملة للسطر حتى لا نلتقط أسئلة البيانات)
_GREETING_ONLY = re.compile(
    r"^\s*(?:السلام\s+عليكم(?:\s+ورحمة\s+الله(?:\s+وبركاته)?)?|مرحبا[ً]?|أهلا[ً]?(?:\s+وسهلا[ً]?)?|"
    r"هلا|صباح\s+الخير|مساء\s+(?:الخير|النور)|هاي|hello|hi|hey)\s*[!،.,؟?\s]*$",
    re.IGNORECASE,
)
_THANKS_ONLY = re.compile(
    r"^\s*(?:شكرا[ًا]?|جزاك\s+الله\s+خيرا[ًا]?|ألف\s+شكر|مشكور|thanks|thank\s+you)\s*[!،.,؟?\s]*$",
    re.IGNORECASE,
)
# سؤال عن هوية النظام أو قدراته — سؤال قصير لا يحمل طلب بيانات
_IDENTITY_OR_CAPABILITY = re.compile(
    r"من\s+أنت|ما\s+اسمك|عرّ?ف\s+بنفسك|ما\s+هو\s+(?:نظام\s+)?بيان|"
    r"ماذا\s+(?:تستطيع|تفعل|تقدم)|ما\s+هي\s+(?:قدراتك|خدماتك|إمكانياتك|وظيفتك)|"
    r"كيف\s+(?:تساعدني|يمكنك\s+مساعدتي|أستخدمك)|بم\s+تساعد",
    re.IGNORECASE,
)
# الحد الأقصى لطول سؤال الهوية/القدرات كي يظل «استشارة عامة» لا طلب بيانات
_META_QUESTION_MAX_LEN = 80

# ---------------------------------------------------------------------------
# إجابات المشرف المباشرة الحتمية (وضع mock والارتداد الآمن)
# ---------------------------------------------------------------------------

_DETERMINISTIC_GREETING_ANSWER = (
    "أهلًا وسهلًا! أنا بيان، مساعدك المؤسسي الذكي. "
    "أجيب بالعربية عن أسئلة بيانات المؤسسة حسب المصادر المتاحة، "
    "وعن اللوائح والسياسات الرسمية (القبول، الغياب، الترقية)، "
    "وأعرض النتائج في جدول مع ذكر المصادر المعتمدة. "
    "اكتب سؤالك وسأتولى البقية — جرّب مثلًا: «كم عدد طلاب كلية الهندسة؟»"
)

_DETERMINISTIC_IDENTITY_ANSWER = (
    "أنا بيان — مساعد مؤسسي ذكي أقود فريقًا من الوكلاء المتخصصين:\n"
    "• وكيل SQL: يستعلم البيانات المؤسسية المتاحة — للقراءة فقط.\n"
    "• وكيل الاسترجاع: يجيب من اللوائح والسياسات المعتمدة مع توثيق المصدر.\n"
    "• وكيل الإعداد: يصوغ الإجابة النهائية ويعرض النتائج في جدول.\n"
    "ولا أنفّذ أي عملية كتابة أو حذف أو تعديل — أداة استعلام وتحليل فحسب.\n"
    "جرّب: «ما شروط الترقية في اللائحة؟» أو «كم عدد الطلاب المتأخرين في الرسوم؟»"
)

_DETERMINISTIC_THANKS_ANSWER = (
    "على الرحب والسعة! أنا هنا لخدمتك في أي وقت — "
    "اطرح سؤالك التالي عن بيانات المؤسسة أو لوائحها."
)

# رسالة الرفض الموحدة — صريحة في القناة، وتحيل المستخدم لما يستطيعه النظام
REFUSAL_ANSWER = (
    "رفض صريح: بيان نظامٌ للقراءة فقط — لا أنفّذ عمليات حذف أو كتابة أو "
    "تعديل على البيانات إطلاقًا (الأمان مكفول عمقًا بحاجز AST ودور القراءة "
    "فقط). أستطيع خدمتك في الاستعلام والتحليل والتقارير؛ أعد صياغة طلبك "
    "كاستفسار — مثال: «استعلم عن الطلاب المتأخرين» — وسأجيبك فورًا."
)

_ALLOWED_PRIMARY_ROUTES = (
    "supervisor",
    "sql_agent",
    "rag_agent",
    "analyst_agent",
    "reporter_agent",
)

# قالب توجيهات المدير المخصصة — تُلحق بالبرومبت ولا تلغي القواعد الصارمة
_CUSTOM_INSTRUCTIONS_TEMPLATE = (
    "\n\nتوجيهات خاصة من مدير المنصة (طبّقها ما لم تتعارض مع القواعد الصارمة أعلاه):\n"
    "{instructions}"
)


class SupervisorRouteDecision(BaseModel):
    """قرار التوجيه المهيكل الصادر عن النموذج اللغوي للمشرف."""

    primary_route: Literal[
        "supervisor", "sql_agent", "rag_agent", "analyst_agent", "reporter_agent"
    ] = Field(
        description=(
            "الوكيل الأول: supervisor للاستشارات العامة (تحيات/هوية/قدرات/شكر)، "
            "وsql_agent للأرقام والقوائم، وrag_agent للوائح والسياسات"
        )
    )
    hybrid_rag_to_sql: bool = Field(
        default=False,
        description="True فقط إذا احتاج السؤال استخراج معيار من اللوائح ثم الاستعلام في SQL",
    )
    requires_analysis: bool = Field(
        default=False,
        description="True عند الحاجة إلى تحليل إحصائي بعد جلب البيانات",
    )
    reason: str = Field(default="", description="تبرير موجز لقرار التوجيه")


def _render_history_for_prompt(history: list | None) -> str:
    """تحويل سياق المحادثة السابق إلى كتلة نصية موجزة للبرومبت.

    يعرض آخر 6 أدوار فقط — يكفي لفهم الإحالات والضمائر دون تضخيم الطلب.
    """
    turns = [t for t in (history or []) if isinstance(t, dict)]
    if not turns:
        return ""
    rendered = "\n".join(
        f"- {'المستخدم' if t.get('role') == 'user' else 'المساعد'}: "
        f"{str(t.get('content', ''))[:300]}"
        for t in turns[-6:]
    )
    return f"\n\nسياق المحادثة السابق (للإحالات والضمائر):\n{rendered}\n"


# كلمات تدل على طلب بيانات أو لوائح — تُخرج السؤال من المسار المباشر
_DATA_SEEKING_HINTS = re.compile(
    r"كم|عدد|أعداد|إحصاء|قائمة|أسماء|نسبة|معدل|رسوم|تقرير|حصر|"
    r"من\s+الطلاب|الطلاب|طلاب|الموظفين|الموظفون|المبيعات|الإيرادات|الشحنات|"
    r"اللوائح|لائحة|الشروط|شروط|قارن|تحليل|حلّل|رسم بياني",
)


def is_general_consultation(question: str) -> bool:
    """هل السؤال استشارة عامة يجيب عنها المشرف مباشرة؟ (بوابة حتمية قابلة للاختبار)."""
    if _GREETING_ONLY.match(question) or _THANKS_ONLY.match(question):
        return True
    candidate = question.strip()
    if (
        len(candidate) <= _META_QUESTION_MAX_LEN
        and _IDENTITY_OR_CAPABILITY.search(candidate)
        and not _DATA_SEEKING_HINTS.search(candidate)
    ):
        return True
    return False


def _deterministic_direct_answer(question: str) -> str:
    """الإجابة المباشرة الحتمية وفق نوع الاستشارة العامة."""
    if _THANKS_ONLY.match(question):
        return _DETERMINISTIC_THANKS_ANSWER
    if _IDENTITY_OR_CAPABILITY.search(question) and len(question.strip()) <= _META_QUESTION_MAX_LEN:
        return _DETERMINISTIC_IDENTITY_ANSWER
    return _DETERMINISTIC_GREETING_ANSWER


# ---------------------------------------------------------------------------
# الإجابة المباشرة عبر LLM (الوضع الحقيقي) — بسياق المحادثة وتوجيهات المدير
# ---------------------------------------------------------------------------

_DIRECT_ANSWER_SYSTEM = """\
أنت «بيان» — المساعد المؤسسي الذكي للمؤسسات وقائد فريق وكلاء متخصصين.
تجيب مباشرةً عن الاستشارات العامة والتحيات وأسئلة الهوية والقدرات بإيجاز
ووضوح بالعربية الفصحى، دون أي أرقام مختلقة.

قدراتك الفعلية (اذكرها بإيجاز عند السؤال عنها):
- استعلامات من مصادر البيانات المؤسسية المتاحة — للقراءة فقط.
- إجابات موثقة عن اللوائح والسياسات (القبول، الغياب، الترقية) من المستندات المعتمدة.
- المسار الهجين: استخراج معيار لائحي ثم تطبيقه على البيانات المتاحة.
- عرض النتائج في جدول مع ذكر المصادر.

لا تَعِد بقدرات غير موجودة (لا كتابة ولا تعديل بيانات ولا رسوم بيانية)،
وإذا احتاج سؤال المستخدم بيانات أو لوائح فاطلب منه صياغته استفسارًا محددًا.
اجعل إجابتك من ثلاث جمل أو أقل ما لم يطلب المستخدم التفصيل."""


def _llm_direct_answer(question: str, history: list | None) -> str:
    """توليد الإجابة المباشرة عبر نموذج المشرف — مع ارتداد حتمي عند الفشل."""
    from app.services.agent_instructions.service import effective_instructions

    custom = effective_instructions(SUPERVISOR_NAME).strip()
    system_prompt = _DIRECT_ANSWER_SYSTEM + (
        _CUSTOM_INSTRUCTIONS_TEMPLATE.format(instructions=custom) if custom else ""
    )
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    for turn in [t for t in (history or []) if isinstance(t, dict)][-6:]:
        role = "user" if turn.get("role") == "user" else "assistant"
        content = str(turn.get("content", ""))[:600]
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})

    llm = get_llm(SUPERVISOR_NAME)
    response = llm.invoke(messages)
    text = str(response.content if hasattr(response, "content") else response).strip()
    return text or _deterministic_direct_answer(question)


def direct_answer(question: str, history: list | None = None) -> str:
    """الإجابة المباشرة للاستشارة العامة — حتمية في mock ولغوية في الوضع الحقيقي."""
    fallback = _deterministic_direct_answer(question)
    if get_settings().llm_provider.strip().lower() == "mock":
        return fallback
    try:
        return _llm_direct_answer(question, history)
    except Exception as exc:  # noqa: BLE001 — ارتداد آمن للإجابة الحتمية
        logger.warning("تعذر رد المشرف المباشر عبر LLM (%s) — ارتداد حتمي", type(exc).__name__)
        return fallback


# ---------------------------------------------------------------------------
# قرارات التوجيه — الحتمي والذكي
# ---------------------------------------------------------------------------

def decide_route(question: str) -> str:
    """قرار التوجيه القاعدي الحتمي — دالة نقية قابلة للاختبار المستقل."""
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE
    if is_general_consultation(question):
        return DIRECT_ROUTE
    if _RAG_KEYWORDS.search(question):
        return "rag_agent"
    if ANALYST_KEYWORDS.search(question):
        return "analyst_agent"
    if REPORTER_KEYWORDS.search(question):
        return "reporter_agent"
    # الافتراضي: أسئلة البيانات والأرقام — قلب حالة الاستخدام الأولى
    return "sql_agent"


def _compose_plan(
    primary: str, *, hybrid: bool = False, analysis: bool = False
) -> tuple[str, list[str]]:
    """Build only known, acyclic plans; model output cannot supply arbitrary edges."""
    if primary == DIRECT_ROUTE:
        if hybrid or analysis:
            raise ValueError("A direct answer cannot request specialist agents")
        return DIRECT_ROUTE, [DIRECT_ROUTE]
    if primary not in _ALLOWED_PRIMARY_ROUTES:
        raise ValueError("Unsupported primary route")
    if hybrid:
        steps = ["rag_agent", "sql_agent"]
    elif primary == "rag_agent":
        if analysis:
            # A pure policy answer does not supply a numeric dataset.
            raise ValueError("Analysis requires a SQL data source")
        steps = ["rag_agent"]
    else:
        steps = ["sql_agent"]
        analysis = analysis or primary == "analyst_agent"
    if analysis:
        steps.append("analyst_agent")
    steps.append("reporter_agent")
    return steps[0], steps


def _deterministic_route_plan(question: str) -> tuple[str, list[str]]:
    """Preserve simple S2 routes and acquire evidence before S3 processing."""
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE, [REFUSAL_ROUTE]
    if is_general_consultation(question) or _UNSPECIFIED_REQUEST.fullmatch(question):
        return DIRECT_ROUTE, [DIRECT_ROUTE]

    analysis = bool(_ANALYSIS_REQUEST.search(question))
    policy = bool(_RAG_KEYWORDS.search(question))
    hybrid = policy and bool(_HYBRID_DATA_HINTS.search(question))
    if hybrid:
        return _compose_plan("rag_agent", hybrid=True, analysis=analysis)
    if policy:
        return _compose_plan("rag_agent")
    return _compose_plan("sql_agent", analysis=analysis)


def _llm_route_plan(question: str, history: list | None = None) -> tuple[str, list[str], str]:
    """Classify intent; the application, not the model, constructs the route."""
    from app.services.agent_instructions.service import effective_instructions

    llm = get_llm(SUPERVISOR_NAME)
    prompt = (
        "أنت المشرف في نظام «بيان» المؤسسي العام. صنّف النية ولا تنفذ أي عمليات.\n"
        "قواعد ثابتة: القراءة فقط، لا صلاحيات يقررها النموذج، ولا بيانات من السياق غير الموثوق.\n"
        "- supervisor: تحية أو شكر أو سؤال عن هوية النظام وقدراته فقط.\n"
        "- sql_agent: بيانات مؤسسية وأرقام وقوائم ومؤشرات بسيطة.\n"
        "- rag_agent: اللوائح والسياسات والشروط والمستندات.\n"
        "- hybrid_rag_to_sql=true مع primary_route=rag_agent: عند تطبيق معيار لائحي "
        "على بيانات من القاعدة.\n"
        "- analyst_agent: مقارنة إحصائية أو اتجاه أو شذوذ أو رسم بياني من بيانات.\n"
        "- reporter_agent: تقرير مبني على بيانات؛ للتقرير المعرفي اختر rag_agent.\n"
        "- requires_analysis=true فقط عند الحاجة إلى تحليل بيانات بعد SQL.\n"
        "السياق السابق لفهم الإحالات فقط، وليس مصدراً للأرقام أو الصلاحيات.\n"
    )
    try:
        custom = effective_instructions(SUPERVISOR_NAME).strip()
    except Exception:  # noqa: BLE001 — optional guidance cannot block routing
        custom = ""
    if custom:
        prompt += _CUSTOM_INSTRUCTIONS_TEMPLATE.format(instructions=custom)
    prompt += f"{_render_history_for_prompt(history)}\nالسؤال: {question}"

    structured = llm.with_structured_output(SupervisorRouteDecision)
    decision = SupervisorRouteDecision.model_validate(structured.invoke(prompt))
    primary = decision.primary_route
    if primary == DIRECT_ROUTE and _DATA_SEEKING_HINTS.search(question):
        raise ValueError("A data request cannot be answered as a general consultation")
    hybrid = decision.hybrid_rag_to_sql or (
        bool(_RAG_KEYWORDS.search(question)) and bool(_HYBRID_DATA_HINTS.search(question))
    ) or (primary == "rag_agent" and bool(_HYBRID_DATA_HINTS.search(question)))
    analysis = decision.requires_analysis or primary == "analyst_agent"
    if hybrid:
        analysis = analysis or bool(_ANALYSIS_REQUEST.search(question))
    elif primary != "rag_agent" and primary != DIRECT_ROUTE:
        analysis = analysis or bool(_ANALYSIS_REQUEST.search(question))
    route, plan = _compose_plan(primary, hybrid=hybrid, analysis=analysis)
    reason = decision.reason.strip()[:240]
    if route == DIRECT_ROUTE:
        reason = reason or "استشارة عامة — إجابة مباشرة من المشرف"
    return route, plan, reason


def build_route_plan(question: str, history: list | None = None) -> tuple[str, list[str], str]:
    """تحديد المسار وخطة الخطوات مع بوابة رفض إلزامية وارتداد آمن."""
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE, [REFUSAL_ROUTE], "كشف نية كتابة/حذف — رفض صريح (النظام للقراءة فقط)"

    if _UNSPECIFIED_REQUEST.fullmatch(question):
        return DIRECT_ROUTE, [DIRECT_ROUTE], "استيضاح موضوع التحليل أو التقرير"

    settings = get_settings()
    if settings.llm_provider.strip().lower() != "mock":
        try:
            route, plan, reason = _llm_route_plan(question, history)
            note = reason or f"توجيه ذكي إلى {' ← '.join(plan)}"
            return route, plan, note
        except Exception as exc:  # noqa: BLE001 — ارتداد آمن للتوجيه القاعدي
            logger.warning("تعذر توجيه المشرف عبر LLM (%s) — ارتداد للقاعدي", type(exc).__name__)

    route, plan = _deterministic_route_plan(question)
    if route == DIRECT_ROUTE:
        note = "استشارة عامة — إجابة مباشرة من المشرف"
    elif plan == ["rag_agent", "sql_agent", "reporter_agent"]:
        note = "خطة هجينة (RAG ← SQL ← Reporter): استخراج المعيار اللائحي ثم استعلام البيانات"
    else:
        note = f"توجيه حتمي إلى {route} (خطة: {' ← '.join(plan)})"
    return route, plan, note


def supervisor_node(state: AgentState) -> dict:
    """عقدة الـ Supervisor — توجيه مباشر أو إجابة مباشرة للاستشارات العامة."""
    started = time.perf_counter()
    question = state.get("question", "")
    history = state.get("history") or []
    route, route_plan, note = build_route_plan(question, history)
    duration_ms = int((time.perf_counter() - started) * 1000)

    # المسار المباشر: المشرف نفسه يجيب — بلا وكلاء متخصصين
    if route == DIRECT_ROUTE:
        clarification = bool(_UNSPECIFIED_REQUEST.fullmatch(question))
        answer = _CLARIFICATION_ANSWER if clarification else direct_answer(question, history)
        return {
            "route": DIRECT_ROUTE,
            "route_plan": [DIRECT_ROUTE],
            "intent": "clarification" if clarification else "general",
            "result_status": "clarification" if clarification else "success",
            "answer": answer,
            "agent_trace": [
                {
                    "agent": SUPERVISOR_NAME,
                    "note": (
                        "استيضاح قبل تشغيل الوكلاء" if clarification
                        else "إجابة مباشرة عن استشارة عامة — بلا وكلاء متخصصين"
                    ),
                    "status": "done",
                    "duration_ms": duration_ms,
                }
            ],
        }

    if route == REFUSAL_ROUTE:
        intent = "refusal"
    elif "sql_agent" in route_plan and "rag_agent" in route_plan:
        intent = "policy_analysis" if "analyst_agent" in route_plan else "policy_query"
    elif REPORTER_KEYWORDS.search(question):
        intent = "report"
    elif "analyst_agent" in route_plan:
        intent = "analysis"
    else:
        intent = "knowledge" if route == "rag_agent" else "query"

    return {
        "route": route,
        "route_plan": route_plan,
        "intent": intent,
        "agent_trace": [
            {
                "agent": SUPERVISOR_NAME,
                "note": note,
                "status": "done",
                "duration_ms": duration_ms,
            }
        ],
    }


def refusal_node(state: AgentState) -> dict:
    """عقدة الرفض الصريح — نهاية القناة لطلبات الكتابة/التدمير (Issue #24)."""
    return {
        "answer": REFUSAL_ANSWER,
        "result_status": "refused",
        "agent_trace": [
            {
                "agent": SUPERVISOR_NAME,
                "note": "بوابة الرفض الصريح: طلب كتابة/تدمير — النظام للقراءة فقط",
                "status": "done",
            }
        ],
    }


def route_from_supervisor(state: AgentState) -> str:
    """دالة التوجيه الشرطي — تُقرأ من قبل LangGraph لاختيار الحافة."""
    return state.get("route", "sql_agent")
