"""وكيل المُعِدّ — يجمع مخرجات الوكلاء في إجابة عربية نهائية موثّقة (Sprint 2).

المسؤولية (وفق الفصل الرابع — القسم 4.2):
  - المُعِدّ لا يستحدث بيانات ولا مصادر؛ مادته حصراً من مخرجات العقد السابقة:
    `query_results`، `rag_context`، `citations`، `policy_context`، و`answer` الأولي.
  - يصوغ إجابة عربية موجزة تبدأ بالجواب المباشر ثم التفصيل.
  - في وضع `mock`: صياغة حتمية نظيفة تدمج المخرجات المتوفرة دون أي اتصال خارجي.
"""

import time
from typing import Any

from app.agents.intent_rules import report_requested
from app.agents.report_builder import build_structured_report
from app.agents.state import AgentState
from app.core.config import get_settings
from app.core.logging import logger
from app.llm.provider import get_llm
from app.schemas.analytics import WarningItem
from app.services.agent_instructions.service import effective_instructions

REPORTER_AGENT_NAME = "reporter_agent"


def _summarize_citations(citations: list[dict[str, Any]]) -> str:
    """استخلاص قائمة عناوين المصادر دون تكرار."""
    seen: list[str] = []
    for item in citations:
        title = str(item.get("doc_title") or "").strip()
        section = str(item.get("section") or "").strip()
        label = f"{title} ({section})" if title and section else title
        if label and label not in seen:
            seen.append(label)
    return "، ".join(seen)


def _deterministic_synthesis(state: AgentState) -> tuple[str, str]:
    """صياغة عربية حتمية منضبطة بالمخرجات الفعلية في الحالة."""
    prior_answer = (state.get("answer") or "").strip()
    results = state.get("query_results") or []
    citations = state.get("citations") or []
    policy_context = (state.get("policy_context") or "").strip()
    error = (state.get("error") or "").strip()
    plan = state.get("route_plan") or []

    # 1) إذا تعذر التنفيذ أو رفضت عقدة سابقة لغياب الدليل: احفظ الرسالة الصريحة
    # A skipped SQL step cannot be presented as a completed hybrid answer.
    sql_ran = any(
        entry.get("agent") == "sql_agent" for entry in state.get("agent_trace", [])
    )
    if "sql_agent" in plan and "rag_agent" in plan and not sql_ran:
        message = "لم يُنفذ الاستعلام لأن المعيار اللائحي الموثق غير كافٍ."
        if error:
            message = "لم يُنفذ الاستعلام لتعذر استرجاع المعيار اللائحي الموثق."
        return f"{prior_answer}\n\n{message}".strip(), "إيقاف المسار الهجين عند نقص الدليل"

    if error and not results and not citations:
        return (
            prior_answer or "تعذر استكمال الطلب لعدم توفر بيانات أو مراجع كافية.",
            "نقل اعتذار منضبط عن نقص البيانات/المراجع دون اختراع",
        )

    # 2) المسار الهجين (RAG + SQL): دمج المعيار اللائحي مع نتيجة البيانات
    if citations and (results or "sql_agent" in plan):
        sources_text = _summarize_citations(citations)
        parts: list[str] = []
        if policy_context:
            parts.append(f"بحسب المعيار المستخرج من اللوائح ({policy_context}):")
        if results:
            count = len(results)
            if state.get("rows_truncated"):
                parts.append(f"أظهر الاستعلام النتائج المطابقة (تم الاقتصاص عند {count} صفاً).")
            else:
                parts.append(f"تم استخراج {count} نتيجة مطابقة من قاعدة البيانات.")
        elif prior_answer:
            parts.append(prior_answer)
        if (
            (state.get("analysis") or state.get("result_status") == "partial")
            and prior_answer and results
        ):
            parts.append(prior_answer)
        if sources_text:
            parts.append(f"المصدر المعتمد: {sources_text}.")
        return " ".join(parts).strip(), "دمج هجين (معيار لائحي + نتائج بيانات + توثيق المصدر)"

    # 3) مسار RAG فقط
    if citations:
        if prior_answer:
            return prior_answer, f"تنسيق إجابة RAG موثّقة بـ {len(citations)} مصدر"
        sources_text = _summarize_citations(citations)
        return (
            f"تم العثور على {len(citations)} مرجع ذي صلة ({sources_text}).",
            "تلخيص مراجع RAG",
        )

    # 4) مسار SQL فقط
    if results:
        if prior_answer:
            return prior_answer, f"تنسيق مخرجات SQL ({len(results)} صف)"
        return f"تم تنفيذ الاستعلام بنجاح وإرجاع {len(results)} صفاً.", "تلخيص نتائج SQL"

    # 5) حالة عدم وجود بيانات أو استدعاء مباشر لـ reporter_agent
    if prior_answer:
        return prior_answer, "تمرير الإجابة المنسقة"
    return (
        "تم استلام الطلب عبر وكيل المُعِدّ، ولم تتوفر نتائج جدولية أو مستندات لعرضها.",
        "إفصاح منضبط عن غياب المخرجات",
    )


def _llm_synthesis(state: AgentState, fallback_answer: str) -> str:
    """صياغة عربية عبر get_llm('reporter') مقيدة ببيانات الحالة فقط."""
    question = state.get("question", "")
    results = state.get("query_results") or []
    citations = state.get("citations") or []
    policy_context = (state.get("policy_context") or "").strip()
    prior_answer = (state.get("answer") or "").strip()

    sources_text = _summarize_citations(citations) if citations else "لا يوجد"
    sample_rows = str(results[:10]) if results else "لا توجد صفوف"
    prompt = (
        "أنت وكيل المُعِدّ في نظام «بيان». صُغ إجابة عربية موجزة وواضحة تبدأ بالجواب المباشر.\n"
        "قواعد صارمة:\n"
        "- لا تخترع أي أرقام أو أسماء أو لوائح غير واردة أدناه.\n"
        "- إذا وُجدت مصادر لائحية فاذكر اسم اللائحة باختصار.\n\n"
        f"السؤال: {question}\n"
        f"المعيار اللائحي: {policy_context or 'لا يوجد'}\n"
        f"المصادر: {sources_text}\n"
        f"عدد صفوف البيانات: {len(results)} | عينة: {sample_rows}\n"
        f"الإجابة الأولية: {prior_answer}\n"
    )
    try:
        custom = effective_instructions(REPORTER_AGENT_NAME).strip()
    except Exception:  # noqa: BLE001 — التوجيه الافتراضي يكفي عند أي خلل
        custom = ""
    if custom:
        prompt += (
            "توجيهات خاصة من مدير المنصة (طبّقها ما لم تتعارض مع القواعد الصارمة أعلاه):\n"
            + custom
            + "\n"
        )
    llm = get_llm("reporter")
    response = llm.invoke(prompt)
    text = str(response.content if hasattr(response, "content") else response).strip()
    return text or fallback_answer


def reporter_agent_node(state: AgentState) -> dict:
    """عقدة المُعِدّ — تجميع وصياغة الإجابة النهائية الموثّقة."""
    started = time.perf_counter()
    wants_report = (
        state.get("intent") == "report"
        or state.get("output_format") not in (None, "chat")
        or report_requested(state.get("question", ""))
    )
    if wants_report:
        built = build_structured_report(state)
        return {
            "report": built.report,
            "answer": built.answer,
            "result_status": built.status,
            "warnings": built.new_warnings,
            "agent_trace": [{
                "agent": REPORTER_AGENT_NAME,
                "note": (
                    "تجميع التقرير من الأدلة الفعلية والمؤشرات المنظمة"
                    if built.report is not None else "لم تتوفر أدلة كافية لإنشاء التقرير"
                ),
                "status": "done" if built.report is not None else "skipped",
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }],
        }

    fallback_answer, note = _deterministic_synthesis(state)
    final_answer = fallback_answer

    has_substance = bool(state.get("query_results") or state.get("citations"))
    plan = state.get("route_plan") or []
    sql_ran = any(
        entry.get("agent") == "sql_agent" for entry in state.get("agent_trace", [])
    )
    missing_policy = "rag_agent" in plan and "sql_agent" in plan and not sql_ran
    incomplete = bool(
        state.get("error") or state.get("result_status") == "partial"
        or state.get("rows_truncated")
    )
    if (
        get_settings().llm_provider.strip().lower() != "mock"
        and has_substance and not missing_policy and not incomplete
        and state.get("analysis") is None  # never let the model rewrite computed numbers
    ):
        try:
            final_answer = _llm_synthesis(state, fallback_answer)
        except Exception as exc:  # noqa: BLE001 — ارتداد آمن للصياغة الحتمية
            logger.warning(
                "تعذر صياغة المُعِدّ عبر LLM (%s) — استخدام الصياغة الحتمية",
                type(exc).__name__,
            )
            final_answer = fallback_answer

    update = {}
    if missing_policy:
        update["result_status"] = (
            "partial" if state.get("citations")
            else "failed" if state.get("error") else "empty"
        )
        if update["result_status"] == "partial":
            update["warnings"] = [WarningItem(
                code="missing_policy_evidence",
                message="توقف الاستعلام لأن المعيار اللائحي اللازم غير كافٍ.",
            )]
    return {
        **update,
        "answer": final_answer,
        "agent_trace": [
            {
                "agent": REPORTER_AGENT_NAME,
                "note": note,
                "status": "done",
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        ],
    }
