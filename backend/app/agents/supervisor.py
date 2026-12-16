"""الـ Supervisor — قائد الوكلاء وموجّههم (الوكيل المحوري في بيان).

المسؤولية (وفق الوثيقة — الفصلان 3 و4):
  1. يستقبل السؤال العربي ويحلّل نيّته — بسياق المحادثة عند توفره
  2. يطبّق بوابة الرفض الصريح أولاً لطلبات الكتابة/التدمير (Issue #24)
  3. يجيب مباشرة عن الاستشارات العامة (تحيات، هوية، قدرات، شكر)
     دون توريط أي وكيل متخصص — المسار DIRECT_ROUTE
  4. يبني خطة توجيه (route + route_plan) تدعم:
     - المسار الأحادي المباشر: ["sql_agent", "reporter_agent"] أو ["rag_agent", "reporter_agent"]
     - المسار الهجين الذهبي: ["rag_agent", "sql_agent", "reporter_agent"]
     - مسارات محجوزة لـ Sprint 3: analyst_agent / reporter_agent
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
    r"المستحقين|المتأخرين|قائمة\s+الطلاب|كم\s+عدد\s+الطلاب|اعرض\s+الطلاب|أظهر\s+الطلاب"
)
ANALYST_KEYWORDS = re.compile(r"قارن|مقارنة|تحليل|حلّل|اتجاه|نسبة|أعلى|أقل|لماذا|السبب")
REPORTER_KEYWORDS = re.compile(r"تقرير|ملخص شامل|اعرض.*جدول|صيغة رسمية")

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
    "أهلًا وسهلًا! أنا بيان، مساعدك المؤسسي الذكي للجامعة. "
    "أجيب بالعربية عن أسئلة بيانات الجامعة (أعداد الطلاب، الرسوم، البرامج)، "
    "وعن اللوائح والسياسات الرسمية (القبول، الغياب، الترقية)، "
    "وأعرض النتائج في جدول مع ذكر المصادر المعتمدة. "
    "اكتب سؤالك وسأتولى البقية — جرّب مثلًا: «كم عدد طلاب كلية الهندسة؟»"
)

_DETERMINISTIC_IDENTITY_ANSWER = (
    "أنا بيان — مساعد مؤسسي ذكي أقود فريقًا من الوكلاء المتخصصين:\n"
    "• وكيل SQL: يستعلم بيانات الجامعة الحية (طلاب، رسوم، برامج) — للقراءة فقط.\n"
    "• وكيل الاسترجاع: يجيب من اللوائح والسياسات المعتمدة مع توثيق المصدر.\n"
    "• وكيل الإعداد: يصوغ الإجابة النهائية ويعرض النتائج في جدول.\n"
    "ولا أنفّذ أي عملية كتابة أو حذف أو تعديل — أداة استعلام وتحليل فحسب.\n"
    "جرّب: «ما شروط الترقية في اللائحة؟» أو «كم عدد الطلاب المتأخرين في الرسوم؟»"
)

_DETERMINISTIC_THANKS_ANSWER = (
    "على الرحب والسعة! أنا هنا لخدمتك في أي وقت — "
    "اطرح سؤالك التالي عن بيانات الجامعة أو لوائحها."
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
    r"من\s+الطلاب|الطلاب|طلاب",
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
أنت «بيان» — المساعد المؤسسي الذكي للجامعات وقائد فريق وكلاء متخصصين.
تجيب مباشرةً عن الاستشارات العامة والتحيات وأسئلة الهوية والقدرات بإيجاز
ووضوح بالعربية الفصحى، دون أي أرقام مختلقة.

قدراتك الفعلية (اذكرها بإيجاز عند السؤال عنها):
- استعلامات حية من قاعدة بيانات الجامعة (أعداد الطلاب، الرسوم، البرامج) — للقراءة فقط.
- إجابات موثقة عن اللوائح والسياسات (القبول، الغياب، الترقية) من المستندات المعتمدة.
- المسار الهجين: استخراج معيار لائحي ثم تطبيقه على بيانات الطلاب.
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
    if is_general_consultation(question):
        return DIRECT_ROUTE
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE
    if _RAG_KEYWORDS.search(question):
        return "rag_agent"
    if ANALYST_KEYWORDS.search(question):
        return "analyst_agent"
    if REPORTER_KEYWORDS.search(question):
        return "reporter_agent"
    # الافتراضي: أسئلة البيانات والأرقام — قلب حالة الاستخدام الأولى
    return "sql_agent"


def _deterministic_route_plan(question: str) -> tuple[str, list[str]]:
    """خطة التوجيه القاعدية الحتمية (تدعم المسار الأحادي، التحليلي، والهجين)."""
    if is_general_consultation(question):
        return DIRECT_ROUTE, [DIRECT_ROUTE]
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE, [REFUSAL_ROUTE]
    if _RAG_KEYWORDS.search(question) and _HYBRID_DATA_HINTS.search(question):
        return "rag_agent", ["rag_agent", "sql_agent", "reporter_agent"]
    route = decide_route(question)
    if route == "sql_agent":
        return "sql_agent", ["sql_agent", "reporter_agent"]
    if route == "rag_agent":
        return "rag_agent", ["rag_agent", "reporter_agent"]
    if route in ("analyst_agent", "reporter_agent"):
        # السلسلة التحليلية المعتمدة في الوثيقة (UC-03): استخراج البيانات ثم التحليل ثم الصياغة
        return "sql_agent", ["sql_agent", "analyst_agent", "reporter_agent"]
    return route, [route]


def _llm_route_plan(question: str, history: list | None = None) -> tuple[str, list[str], str]:
    """توجيه ذكي عبر get_llm('supervisor') بإخراج مهيكل — بفهم سياق المحادثة."""
    llm = get_llm(SUPERVISOR_NAME)
    prompt = (
        "أنت الوكيل المشرف في نظام «بيان» الجامعي. صنّف نية السؤال التالي واختر المسار:\n"
        "- supervisor: تحية أو شكر أو سؤال عام عن هوية النظام أو قدراته — إجابة مباشرة.\n"
        "- sql_agent: أسئلة أرقام وإحصاءات وقوائم طلاب ورسوم وبرامج من قاعدة البيانات.\n"
        "- rag_agent: أسئلة عن اللوائح والسياسات والشروط والأنظمة الجامعية.\n"
        "- hybrid_rag_to_sql=true مع primary_route=rag_agent: إذا جمع السؤال بين قاعدة لائحية "
        "(مثل نسبة الغياب المسموحة أو شروط الترقية) وطلب بيانات/أسماء طلاب من القاعدة.\n"
        "- analyst_agent: طلبات مقارنة إحصائية أو تحليل اتجاهات.\n"
        "- reporter_agent: طلب تقرير شامل بصيغة رسمية.\n"
        "إن كان السؤال متابعة لسياق سابق (ضمائر أو إحالات) فخُذ السياق في الحسبان.\n"
        f"{_render_history_for_prompt(history)}"
        f"السؤال: {question}"
    )
    structured = llm.with_structured_output(SupervisorRouteDecision)
    decision: SupervisorRouteDecision = structured.invoke(prompt)
    primary = decision.primary_route
    if primary not in _ALLOWED_PRIMARY_ROUTES:
        raise ValueError(f"مسار غير معتمد: {primary}")
    if primary == DIRECT_ROUTE:
        reason = decision.reason or "استشارة عامة — إجابة مباشرة من المشرف"
        return DIRECT_ROUTE, [DIRECT_ROUTE], reason
    is_hybrid = decision.hybrid_rag_to_sql or (
        primary == "rag_agent" and bool(_HYBRID_DATA_HINTS.search(question))
    )
    if is_hybrid:
        return "rag_agent", ["rag_agent", "sql_agent", "reporter_agent"], decision.reason
    if primary in ("analyst_agent", "reporter_agent"):
        return "sql_agent", ["sql_agent", "analyst_agent", "reporter_agent"], decision.reason
    if primary in ("sql_agent", "rag_agent"):
        return primary, [primary, "reporter_agent"], decision.reason
    return primary, [primary], decision.reason


def build_route_plan(question: str, history: list | None = None) -> tuple[str, list[str], str]:
    """تحديد المسار وخطة الخطوات مع بوابة رفض إلزامية وارتداد آمن."""
    if _DESTRUCTIVE_KEYWORDS.search(question):
        return REFUSAL_ROUTE, [REFUSAL_ROUTE], "كشف نية كتابة/حذف — رفض صريح (النظام للقراءة فقط)"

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
        answer = direct_answer(question, history)
        return {
            "route": DIRECT_ROUTE,
            "route_plan": [DIRECT_ROUTE],
            "answer": answer,
            "agent_trace": [
                {
                    "agent": SUPERVISOR_NAME,
                    "note": "إجابة مباشرة عن استشارة عامة — بلا وكلاء متخصصين",
                    "status": "done",
                    "duration_ms": duration_ms,
                }
            ],
        }

    return {
        "route": route,
        "route_plan": route_plan,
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
