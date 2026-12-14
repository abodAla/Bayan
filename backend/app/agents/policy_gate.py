"""Minimum provenance gate for the existing text-based RAG → SQL contract.

This verifies a criterion is present in retrieved excerpts. It does NOT establish
that a rule is semantically complete, applicable, or authorized.
"""

import re
import unicodedata

from app.schemas.chat import CitationItem

# A document/article number is not a numeric policy condition.
_CRITERION = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:[%٪]|ساعة|ساعات|أيام|يوم|أسبوع|أسابيع|"
    r"ريال|دولار|درجة|نقطة|hours?|days?|weeks?|usd|yer)"
    r"|(?:حد\s+أدنى|حد\s+أقصى|الحد\s+الأدنى|الحد\s+الأقصى|"
    r"لا\s+(?:يقل|يزيد|يتجاوز)|أقل\s+من|أكثر\s+من|معدل|نسبة|"
    r"غرامة|رسوم|maximum|minimum|at least|at most|exceeds?)"
    r"[^.؛!\n]{0,40}\d",
    re.IGNORECASE,
)


def _canonical(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def grounded_policy_context(citations: list, context: str) -> bool:
    if not citations or not isinstance(context, str) or not context.strip():
        return False
    # Current extract_policy_context produces at most two source-prefixed clauses.
    clauses = context.split(" | ")
    if len(clauses) > 2:
        return False
    try:
        sources = [CitationItem.model_validate(c) for c in citations]
    except (ValueError, TypeError):
        return False
    for raw in clauses:
        clause = _canonical(raw)
        if not clause or not re.search(r"\d", clause):
            return False
        found = False
        for source in sources:
            prefixes = [_canonical(source.doc_title) + ":"]
            if source.section:
                prefixes.append(_canonical(f"{source.doc_title} ({source.section}):"))
            candidate = clause
            for prefix in prefixes:
                if candidate.startswith(prefix):
                    candidate = candidate[len(prefix):].strip()
                    break
            if (
                len(candidate) >= 5
                and _CRITERION.search(candidate)
                and candidate in _canonical(source.excerpt)
            ):
                found = True
                break
        if not found:
            return False
    return True
