"""وكيل RAG — يسترجع الإجابات الموثقة من لوائح الجامعة عبر pgvector ويمنع الهلوسة.

التدفق (Issue #48 — Sprint 2، ومخزن المتجهات pgvector وفق ADR-008):
  1. قراءة السؤال ومعرّف المؤسسة (tenant_id) من AgentState؛ الإيقاف الآمن عند غياب المؤسسة.
  2. تطبيع السؤال العربي عبر normalize_for_embedding.
  3. تضمين السؤال عبر المصنع الموحّد get_embeddings (mock | ollama | openai | gemini).
  4. البحث في bayan_ingestion.document_points (top_k=5) عبر PgVectorDocumentIndex
     + TenantScope — فلتر المؤسسة والتصنيف داخل SQL نفسه والنتائج موثّقة
     بنيوياً من الجيل المرجعي الحالي، ثم تطبيق عتبة التشابه القابلة للضبط.
  5. عند غياب المقاطع المؤهلة: الامتناع الرسمي دون استدعاء النموذج وإرجاع citations=[].
  6. عند توافر المقاطع: بناء citations وفق CitationItem من بيانات المقاطع الحقيقية،
     وتجميع rag_context، واستخلاص policy_context للمعايير الرقمية المدعومة
     في المسار الهجين، ثم توليد الإجابة المقيدة بالنصوص عبر get_llm("rag").
"""

import re
import time
from typing import Any

from app.agents.state import AgentState
from app.core.config import get_settings
from app.core.embeddings import get_embeddings
from app.core.logging import logger
from app.llm.prompts.rag_answering import (
    PROMPT_VERSION,
    REFUSAL_ANSWER,
    build_rag_messages,
)
from app.llm.provider import get_llm
from app.schemas.chat import CitationItem
from app.services.agent_instructions.service import effective_instructions
from app.services.auth.security.agent_access import check_document_access
from app.services.auth.security.masking import redact_text
from app.services.ingestion.exceptions import (
    TenantIsolationError,
    TenantScopeError,
)
from app.services.ingestion.models import SearchHit
from app.services.ingestion.normalizer import normalize_for_embedding
from app.services.ingestion.runtime import get_document_index
from app.services.ingestion.tenant_scope import TenantScope

RAG_AGENT_NAME = "rag_agent"
DEFAULT_TOP_K = 5
DEFAULT_SCORE_THRESHOLD = 0.35

_SENTENCE_SPLIT = re.compile(r"(?<!\d)[.؛!\n]+(?!\d)")
_NUMERIC_CRITERION = re.compile(
    r"(?:[0-9٠-٩]+(?:[.,][0-9٠-٩]+)?\s*[%٪]|"
    r"(?:لا\s+(?:يقل|يزيد|يتجاوز)|أقل\s+من|أكثر\s+من|فأكثر|فأقل|"
    r"حد\s+أدنى|حد\s+أقصى|معدل|نسبة|غرامة|رسوم|مكافأة|خصم|"
    r"ساعة|ساعات|أسبوع|أسابيع|يوم|أيام|فصل|فصول|دولار|ريال)"
    r"[^.؛!\n]{0,40}[0-9٠-٩]+|"
    r"[0-9٠-٩]+(?:[.,][0-9٠-٩]+)?\s*"
    r"(?:ساعة|ساعات|أسبوع|أسابيع|يوم|أيام|فصل|فصول|دولار|ريال|نقطة|درجة))",
    re.UNICODE,
)


def resolve_score_threshold(override: float | None = None) -> float:
    """تحديد عتبة التشابه القابلة للضبط في النطاق [0.0, 1.0]."""
    if override is not None:
        value = float(override)
        if not 0.0 <= value <= 1.0:
            raise ValueError("score_threshold يجب أن يكون بين 0.0 و 1.0")
        return value

    # الإعداد الرسمي أولاً (قابل للتحرير وقت التشغيل عبر بوابة الإعدادات)،
    # ثم متغير البيئة للتجارب السريعة، ثم الافتراض المعتمد.
    settings = get_settings()
    try:
        configured = float(settings.rag_score_threshold)
        if 0.0 <= configured <= 1.0:
            return configured
        logger.warning(
            "قيمة RAG_SCORE_THRESHOLD خارج النطاق [0, 1]: %s", configured
        )
    except (TypeError, ValueError):
        logger.warning("قيمة RAG_SCORE_THRESHOLD غير رقمية: %s", settings.rag_score_threshold)

    return DEFAULT_SCORE_THRESHOLD


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


def _refusal_result(
    started: float,
    *,
    note: str,
    status: str = "done",
    error: str | None = None,
) -> dict[str, Any]:
    """بناء مخرج امتناع آمن ومتوافق مع reducers الإلحاقية في AgentState."""
    trace_entry: dict[str, Any] = {
        "agent": RAG_AGENT_NAME,
        "note": note,
        "status": status,
        "duration_ms": _elapsed_ms(started),
        "prompt_version": PROMPT_VERSION,
    }
    result: dict[str, Any] = {
        "rag_context": [],
        "citations": [],
        "policy_context": "",
        "answer": REFUSAL_ANSWER,
        "agent_trace": [trace_entry],
    }
    if error:
        result["error"] = error
    return result


def _hit_to_citation(hit: SearchHit) -> dict[str, Any] | None:
    """تحويل نتيجة بحث موثقة إلى قاموس مطابق لعقد CitationItem."""
    payload = hit.payload or {}
    excerpt = str(
        payload.get("content")
        or payload.get("text")
        or payload.get("excerpt")
        or ""
    ).strip()
    if not excerpt:
        return None

    doc_id = str(
        payload.get("document_id")
        or payload.get("doc_id")
        or hit.point_id
        or ""
    ).strip()
    doc_title = str(
        payload.get("title")
        or payload.get("document")
        or payload.get("doc_title")
        or payload.get("source_file")
        or doc_id
    ).strip()
    if not doc_id or not doc_title:
        return None

    raw_section = payload.get("section") or payload.get("article_id")
    section = str(raw_section).strip() if raw_section is not None else None
    if section == "":
        section = None

    page: int | None = None
    raw_page = payload.get("page_number") if "page_number" in payload else payload.get("page")
    if raw_page is not None and not isinstance(raw_page, bool):
        try:
            parsed_page = int(raw_page)
            if parsed_page >= 1:
                page = parsed_page
        except (TypeError, ValueError):
            page = None

    clamped_score = round(min(1.0, max(0.0, float(hit.score))), 4)
    item = CitationItem(
        doc_id=doc_id,
        doc_title=redact_text(doc_title),
        section=redact_text(section) if section else None,
        page=page,
        excerpt=redact_text(excerpt),
        score=clamped_score,
    )
    return item.model_dump()


def _format_rag_context_entry(citation: dict[str, Any]) -> str:
    """تنسيق مقطع موثق لإلحاقه في rag_context."""
    header = citation["doc_title"]
    if citation.get("section"):
        header = f"{header} — {citation['section']}"
    if citation.get("page") is not None:
        header = f"{header} (ص {citation['page']})"
    return f"[{header}]\n{citation['excerpt']}"


def extract_policy_context(
    citations: list[dict[str, Any]],
    question: str = "",
) -> str:
    """استخلاص معيار رقمي مدعوم نصيًا للمسار الهجين (RAG -> SQL) دون اختلاق."""
    if not citations:
        return ""

    question_tokens = {
        token for token in re.findall(r"[\w]+", question) if len(token) >= 3
    }
    scored_clauses: list[tuple[int, int, str]] = []

    for rank, citation in enumerate(citations):
        excerpt = str(citation.get("excerpt") or "")
        if not excerpt:
            continue
        source = citation["doc_title"]
        if citation.get("section"):
            source = f"{source} ({citation['section']})"

        for clause in _SENTENCE_SPLIT.split(excerpt):
            cleaned = clause.strip(" \t\r\n:،")
            if not cleaned or not _NUMERIC_CRITERION.search(cleaned):
                continue
            overlap = sum(1 for tok in question_tokens if tok in cleaned)
            scored_clauses.append((overlap, -rank, f"{source}: {cleaned}"))

    if not scored_clauses:
        return ""

    scored_clauses.sort(key=lambda item: (item[0], item[1]), reverse=True)
    selected: list[str] = []
    seen: set[str] = set()
    for _, _, entry in scored_clauses:
        if entry in seen:
            continue
        seen.add(entry)
        selected.append(entry)
        if len(selected) >= 2:
            break

    return " | ".join(selected)


def _retrieve_policy_hits(
    scope: TenantScope,
    normalized_question: str,
    *,
    top_k: int,
    score_threshold: float,
) -> tuple[list[SearchHit], str | None]:
    """تضمين السؤال والبحث في pgvector ضمن نطاق المؤسسة وتطبيق العتبة."""
    settings = get_settings()
    vectors = get_embeddings([normalized_question])
    if len(vectors) != 1 or len(vectors[0]) != settings.embedding_dimensions:
        raise ValueError("أبعاد متجه تضمين السؤال لا تطابق الإعداد المعتمد")

    index = get_document_index()
    if not index.has_schema():
        return [], "index_missing"

    hits = index.search(scope, vectors[0], top_k=top_k)
    qualified = [hit for hit in hits if float(hit.score) >= score_threshold]
    qualified.sort(key=lambda hit: float(hit.score), reverse=True)
    return qualified, None


def rag_agent_node(
    state: AgentState,
    *,
    top_k: int = DEFAULT_TOP_K,
    score_threshold: float | None = None,
) -> dict[str, Any]:
    """عقدة وكيل الاسترجاع الموثق — تبحث في اللوائح وتجيب بالمصدر أو تمتنع."""
    started = time.perf_counter()
    question = redact_text(str(state.get("question") or "")).strip()
    if not question:
        return _refusal_result(
            started,
            note="سؤال فارغ — امتناع آمن دون بحث",
            status="skipped",
        )

    raw_tenant_id = state.get("tenant_id")
    try:
        scope = TenantScope.public_only(raw_tenant_id)  # type: ignore[arg-type]
    except TenantScopeError:
        return _refusal_result(
            started,
            note="إيقاف آمن: معرّف المؤسسة (tenant_id) مفقود أو غير صالح",
            status="skipped",
        )

    normalized_question = normalize_for_embedding(question)
    if not normalized_question:
        return _refusal_result(
            started,
            note="سؤال غير صالح بعد التطبيع — امتناع آمن دون بحث",
            status="skipped",
        )

    threshold = resolve_score_threshold(score_threshold)

    try:
        check_document_access(scope.tenant_id)
        qualified_hits, retrieval_status = _retrieve_policy_hits(
            scope,
            normalized_question,
            top_k=top_k,
            score_threshold=threshold,
        )
    except TenantIsolationError:
        logger.error("انتهاك محتمل لعزل المؤسسة أثناء بحث RAG — رفض قاطع")
        return _refusal_result(
            started,
            note="فشل التحقق من عزل المؤسسة — تم إسقاط النتائج",
            status="failed",
            error="tenant_isolation_violation",
        )
    except Exception as exc:  # noqa: BLE001 — صمود مسار المحادثة عند غياب القاعدة أو التضمين
        logger.warning("تعذر تنفيذ استرجاع RAG: %s", type(exc).__name__)
        return _refusal_result(
            started,
            note=f"تعذر الوصول إلى فهرس اللوائح ({type(exc).__name__})",
            status="failed",
            error="retrieval_unavailable",
        )

    if retrieval_status == "index_missing":
        return _refusal_result(
            started,
            note="فهرس المستندات (pgvector) غير مُجهز بعد — امتناع آمن",
        )

    citations: list[dict[str, Any]] = []
    for hit in qualified_hits:
        if hit.payload.get("tenant_id") != scope.tenant_id or any(
            hit.payload[key] not in scope.allowed_security_levels
            for key in ("security_level", "classification") if key in hit.payload
        ):
            continue
        citation = _hit_to_citation(hit)
        if citation is not None:
            citations.append(citation)

    if not citations:
        return _refusal_result(
            started,
            note=f"لا توجد مقاطع مؤهلة فوق عتبة التشابه ({threshold})",
        )

    rag_context = [_format_rag_context_entry(item) for item in citations]
    policy_context = extract_policy_context(citations, question=question)

    try:
        try:
            custom_instructions = effective_instructions(RAG_AGENT_NAME)
        except Exception:  # noqa: BLE001 — التوجيه الافتراضي يكفي عند أي خلل
            custom_instructions = ""
        check_document_access(scope.tenant_id)
        messages = build_rag_messages(
            question, citations, custom_instructions=redact_text(custom_instructions),
        )
        llm = get_llm("rag")
        response = llm.invoke(messages)
        answer_text = str(
            response.content if hasattr(response, "content") else response
        ).strip()
    except Exception as exc:  # noqa: BLE001 — حماية التدفق عند تعذر النموذج
        logger.warning("تعذر توليد إجابة RAG عبر النموذج: %s", type(exc).__name__)
        return _refusal_result(
            started,
            note=f"تعذر استدعاء النموذج اللغوي ({type(exc).__name__})",
            status="failed",
            error="llm_unavailable",
        )

    if not answer_text or answer_text.rstrip(" .!؟") == REFUSAL_ANSWER:
        return _refusal_result(
            started,
            note="النموذج اللغوي أكد عدم كفاية الأدلة — امتناع موثق",
        )

    return {
        "rag_context": rag_context,
        "citations": citations,
        "policy_context": policy_context,
        "answer": redact_text(answer_text),
        "agent_trace": [
            {
                "agent": RAG_AGENT_NAME,
                "note": f"استرجاع موثق: {len(citations)} مقطعًا فوق العتبة ({threshold})",
                "status": "done",
                "duration_ms": _elapsed_ms(started),
                "prompt_version": PROMPT_VERSION,
            }
        ],
    }
