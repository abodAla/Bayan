"""Compose an evidence-bound report; no LLM, DB, file, or persistence calls.

Only previously acquired graph evidence is accepted. This is a report assembly
boundary, not the resource authorization service or an export endpoint.
"""

import math
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.agents.result_projection import normalize_citations
from app.agents.state import AgentState
from app.schemas.analytics import MAX_SAFE_NUMBER, AnalysisPayload, ResultStatus, WarningItem
from app.schemas.chat import (
    TABLE_DISPLAY_MAX_ROWS,
    CitationItem,
    ReportPayload,
    ReportSection,
    TablePayload,
)

MAX_REPORT_COLUMNS = 64
MAX_REPORT_CELL_CHARS = 2000
MAX_TOPIC_CHARS = 500
MAX_EXCERPT_PREVIEW = 500
MAX_EXCERPT_PREVIEWS = 3


@dataclass(frozen=True, slots=True)
class ReportBuild:
    report: ReportPayload | None
    status: ResultStatus
    new_warnings: list[WarningItem]
    answer: str


def _plain_text(value: str) -> str:
    """Plain section/title text. Renderers must still escape all user/SQL content."""
    return "".join(
        char if char in ("\n", "\t") or not unicodedata.category(char).startswith("C") else " "
        for char in value
    ).replace("<", "‹").replace(">", "›").strip()


def _exact_cell(value: Any) -> tuple[Any, bool]:
    """Preserve exact decimal/large integer cells as text, unlike legacy table floats."""
    if value is None or isinstance(value, bool):
        return value, False
    if isinstance(value, int):
        if value.bit_length() > 6000:
            return None, True
        return (value if abs(value) <= MAX_SAFE_NUMBER else str(value)), False
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None, True
        text = str(value)
    elif isinstance(value, float):
        return (value, False) if math.isfinite(value) else (None, True)
    elif isinstance(value, (datetime, date, time)):
        text = value.isoformat()
    elif isinstance(value, UUID):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:
        # No arbitrary object repr, binary data, or nested executable content.
        return None, True
    if len(text) > MAX_REPORT_CELL_CHARS:
        # A cut numeric string would be a different number, not a preview.
        if isinstance(value, Decimal):
            return None, True
        return text[:MAX_REPORT_CELL_CHARS - 1] + "…", True
    return text, False


def _report_table(
    rows: list[dict[str, Any]], execution_truncated: bool,
) -> tuple[TablePayload | None, list[WarningItem]]:
    warnings: list[WarningItem] = []
    if not rows:
        return None, warnings
    columns = list(rows[0]) if isinstance(rows[0], dict) else []
    if (
        not columns or len(columns) > MAX_REPORT_COLUMNS
        or any(not isinstance(c, str) or not c.strip() for c in columns)
        or any(not isinstance(row, dict) or set(row) != set(columns) for row in rows)
    ):
        return None, [WarningItem(
            code="report_table_schema",
            message="تعذر إدراج الجدول بسبب عدم اتساق الأعمدة أو تجاوز حدود العرض.",
        )]
    shown = rows[:TABLE_DISPLAY_MAX_ROWS]
    cells: list[list[Any]] = []
    limited = False
    for row in shown:
        converted = []
        for column in columns:
            value, changed = _exact_cell(row[column])
            limited = limited or changed
            converted.append(value)
        cells.append(converted)
    if limited:
        warnings.append(WarningItem(
            code="report_cell_limited",
            message="بعض خلايا التقرير غير قابلة للعرض الكامل؛ لم تُختلق قيم بديلة.",
        ))
    if len(shown) < len(rows):
        warnings.append(WarningItem(
            code="report_table_preview",
            message=(
                f"جدول التقرير معاينة لأول {len(shown)} من {len(rows)} صفًا مسترجعًا؛ "
                "لا يمثل كامل التفاصيل."
            ),
        ))
    return TablePayload(
        columns=columns, rows=cells,
        truncated=execution_truncated or len(shown) < len(rows) or limited,
    ), warnings


def _citation_label(item: CitationItem) -> str:
    parts = [item.doc_title]
    if item.section:
        parts.append(item.section)
    if item.page is not None:
        parts.append(f"ص {item.page}")
    return _plain_text(" — ".join(parts)) or "مرجع مسترجع"


def _completed(state: AgentState, agent: str) -> bool:
    return any(
        entry.get("agent") == agent and entry.get("status") == "done"
        for entry in state.get("agent_trace", [])
    )


def _attempted(state: AgentState, agent: str) -> bool:
    return any(
        entry.get("agent") == agent and entry.get("status") in ("done", "failed")
        for entry in state.get("agent_trace", [])
    )


def build_structured_report(state: AgentState) -> ReportBuild:
    """Assemble only evidence present in this graph run, keeping limitations visible."""
    if state.get("authorization_context") is not None:
        return ReportBuild(
            None, "refused", [],
            "مسار تفويض الموارد غير متاح؛ لم يُنشأ التقرير.",
        )
    status = state.get("result_status")
    if status in ("refused", "clarification", "failed"):
        return ReportBuild(None, status, [], "لم يُنشأ تقرير لعدم اكتمال الطلب.")

    previous = [
        WarningItem.model_validate(item) for item in state.get("warnings", [])
    ]
    new: list[WarningItem] = []

    def warn(code: str, message: str) -> None:
        if not any(item.code == code for item in previous + new):
            new.append(WarningItem(code=code, message=message))

    sql_done = _completed(state, "sql_agent")
    rag_attempted = _attempted(state, "rag_agent")
    rows = (state.get("query_results") or []) if sql_done else []
    citations = normalize_citations(state.get("citations")) if rag_attempted else []
    plan = state.get("route_plan") or []
    hybrid = "sql_agent" in plan and "rag_agent" in plan

    if hybrid and not sql_done:
        warn(
            "missing_policy_evidence",
            "لم يكتمل الاستعلام المرتبط باللائحة؛ التقرير لا يثبت تطبيق المعيار.",
        )
    if hybrid and sql_done and not citations:
        # This should be unreachable in the compiled graph. Do not publish a
        # policy-dependent report when its prerequisite evidence is absent.
        rows = []
        warn("missing_policy_evidence", "غابت المراجع اللازمة للتقرير المرتبط باللائحة.")
    if state.get("query_results") and not sql_done:
        warn("report_sql_unverified", "استُبعدت نتائج لا يقابلها تنفيذ SQL مكتمل.")
    if state.get("citations") and not rag_attempted:
        warn("report_sources_unverified", "استُبعدت مراجع بلا أثر استرجاع في الطلب الحالي.")
    if state.get("error") or (rag_attempted and not _completed(state, "rag_agent")):
        warn("report_upstream_failure", "تعذر تنفيذ جزء من الطلب؛ عُرضت الأدلة المتاحة فقط.")
    if state.get("rows_truncated") and rows:
        warn("truncated_data", "تم الاقتصاص عند حد صفوف التنفيذ.")
    elif rows and state.get("rows_truncated") is not False:
        warn("report_coverage_unknown", "اكتمال الصفوف المسترجعة غير مؤكد.")

    if not rows and not citations:
        if state.get("error") or status == "failed":
            return ReportBuild(None, "failed", new, "تعذر الحصول على أدلة لإنشاء التقرير.")
        return ReportBuild(
            None, "empty", new, "لا توجد نتائج أو مراجع كافية لإعداد تقرير."
        )

    analysis = None
    if rows and _completed(state, "analyst_agent") and state.get("analysis") is not None:
        analysis = AnalysisPayload.model_validate(state["analysis"])
    if rows and "analyst_agent" in plan and analysis is None:
        warn("report_analysis_missing", "لم يكتمل التحليل المطلوب؛ لم تُختلق مؤشرات.")
    if analysis is not None and analysis.coverage != "complete_for_query":
        warn("report_analysis_coverage", "المؤشرات التحليلية لا تستند إلى تغطية مؤكدة كاملة.")

    table, table_warnings = _report_table(rows, bool(state.get("rows_truncated")))
    for warning in table_warnings:
        warn(warning.code, warning.message)

    if state.get("output_format") not in (None, "chat"):
        warn(
            "report_export_pending",
            "التقرير المنظم متاح؛ لم يُنشأ ملف تنزيل لأن التخزين والتفويض لم يُربطا بعد.",
        )
    if status == "partial" and not (previous or new):
        warn("partial_result", "تعذر استكمال جزء من الطلب.")

    warnings = list({(item.code, item.message): item for item in previous + new}.values())
    partial = bool(warnings or status == "partial" or state.get("error"))

    title = (
        "تقرير مؤسسي تحليلي ومرجعي" if rows and citations
        else "تقرير مؤسسي تحليلي" if analysis is not None
        else "تقرير بيانات مؤسسية" if rows
        else "تقرير مرجعي مؤسسي"
    )
    facts = []
    if rows:
        facts.append(f"{len(rows)} صفًا مسترجعًا من استعلام البيانات")
    if citations:
        facts.append(f"{len(citations)} مقتطفًا مرجعيًا مسترجعًا")
    summary = "أُعد التقرير من " + " و".join(facts) + "."
    if partial:
        summary += " التقرير جزئي؛ راجع حدود البيانات والتنبيهات."
    sections = []
    topic = _plain_text(state.get("resolved_question") or state.get("question") or "")
    if topic:
        sections.append(ReportSection(title="موضوع الطلب", text=topic[:MAX_TOPIC_CHARS]))

    scope = "نطاق التقرير: الأدلة المسترجعة في هذا الطلب فقط، لا إجمالي المؤسسة."
    if rows:
        scope += f" أُعيد {len(rows)} صفًا."
        if table is not None:
            scope += f" يعرض جدول التقرير {len(table.rows)} صفًا."
    if hybrid:
        scope += " الربط بين اللائحة والبيانات لا يثبت صحة تطبيق كل شروطها."
    scope += " لم تُعتمد فترة تقرير مستقلة من وصف مصدر موثوق."
    sections.append(ReportSection(title="النطاق والمنهجية", text=scope))

    if analysis is not None:
        text = _plain_text(analysis.summary)
        if text:
            sections.append(ReportSection(title="النتائج الإحصائية", text=text))
        if analysis.outliers:
            lines = [
                _plain_text(
                    f"{item.metric_label} | {item.observation_label}: {item.value}؛ "
                    f"الحدود {item.lower} إلى {item.upper}؛ {item.method}."
                )
                for item in analysis.outliers
            ]
            sections.append(ReportSection(
                title="القيم الشاذة",
                text="\n".join(lines) + "\nهذه مؤشرات للمراجعة وليست إثباتًا لخطأ أو مخالفة.",
            ))
    elif rows:
        sections.append(ReportSection(
            title="نتائج الاستعلام",
            text="أُدرجت الصفوف المتاحة في الجدول دون اختلاق إحصاءات إضافية.",
        ))

    if citations:
        previews = []
        for item in citations[:MAX_EXCERPT_PREVIEWS]:
            excerpt = _plain_text(item.excerpt)
            if not excerpt:
                continue
            clipped = excerpt[:MAX_EXCERPT_PREVIEW]
            if len(excerpt) > len(clipped):
                clipped += "…"
            previews.append(f"{_citation_label(item)}\n{clipped}")
        if previews:
            sections.append(ReportSection(
                title="مقتطفات الأدلة المرجعية (معاينة)",
                text="\n\n".join(previews),
            ))
        sections.append(ReportSection(
            title="المصادر المرجعية",
            text="\n".join(_citation_label(item) for item in citations),
        ))

    if warnings:
        sections.append(ReportSection(
            title="القيود والتنبيهات",
            text="\n".join(
                _plain_text(warning.message) or "تنبيه على حدود التقرير."
                for warning in warnings
            ),
        ))

    report = ReportPayload(
        title=title, summary=summary, sections=sections,
        metrics=analysis.metrics if analysis is not None else [],
        charts=analysis.charts if analysis is not None else [],
        tables=[table] if table is not None else [],
        citations=citations, warnings=warnings,
        # report_id/period remain null until a server-owned source establishes them.
    )
    answer = f"{title}\n\n{summary}"
    if analysis is not None:
        answer += "\n\n" + (_plain_text(analysis.summary) or "المؤشرات مرفقة بالتقرير.")
    elif citations:
        answer += "\n\nالمراجع: " + "، ".join(
            dict.fromkeys(_citation_label(item) for item in citations)
        )
    if new:
        answer += "\n\n" + "\n".join(_plain_text(item.message) for item in new)
    return ReportBuild(report, "partial" if partial else "success", new, answer)
