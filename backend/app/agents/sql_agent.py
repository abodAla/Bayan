"""وكيل SQL مع نطاق مؤسسة موثق وتقنيع النتائج قبل خروجها من الخادم.

دوال التحقق التجريبية القديمة متاحة لاختبارات التوافق. تمر العقدة حصراً
عبر بوابة تقرأ فهرس المؤسسة وتربط خطة الأعمدة بالنتيجة الفعلية.
"""

import re
import time
from typing import Any

import psycopg
import sqlglot
import sqlglot.expressions as exp

from app.agents.sql_catalog import CatalogEntry
from app.agents.state import AgentState
from app.core.config import get_settings
from app.llm.prompts.sql_generation import PROMPT_VERSION, build_repair_message
from app.llm.provider import get_llm
from app.services.agent_instructions.service import effective_instructions
from app.services.auth.security.agent_access import query_gateway
from app.services.auth.security.gateway import ProjectionRejected
from app.services.auth.security.masking import redact_text

SQL_AGENT_NAME = "sql_agent"

# مهلات الاتصال والتنفيذ (ثوانٍ)
CONNECT_TIMEOUT = 3
QUERY_TIMEOUT = 5  # ثوانٍ — يُحوَّل إلى ميلي ثانية عند الإرسال لـ PostgreSQL
MAX_ATTEMPTS = 3   # الحد الأقصى الكلي للمحاولات (ليس إعادات بعد الأولى)


# ---------------------------------------------------------------------------
# مطابقة المفاهيم الأولية — تحديد المشاهد المرشحة قبل استدعاء النموذج
# ---------------------------------------------------------------------------

def _select_candidate_views(question: str, catalog: list[CatalogEntry]) -> list[CatalogEntry]:
    """اختيار المشاهد المرشحة بمطابقة مفاهيم الكتالوج مع كلمات السؤال.

    خوارزمية بسيطة وفعّالة:
      - إذا طابق السؤال مفاهيم مشهد → أضفه للمرشحين.
      - إذا لم يطابق شيئاً → أرجع كل الكتالوج (النموذج يختار).
    """
    question_lower = question.lower()
    candidates: list[CatalogEntry] = []

    for entry in catalog:
        for concept in entry.concepts:
            if concept in question_lower or concept in question:
                candidates.append(entry)
                break

    # إذا لم تُطابق أي مفاهيم → أرجع الكتالوج كاملاً
    return candidates if candidates else catalog


# ---------------------------------------------------------------------------
# تحقق AST عبر sqlglot — الحاجز الأمني الحقيقي (يستبدل guard_sql النصي)
# ---------------------------------------------------------------------------

# أنواع العبارات المحظورة بشكل قاطع
_FORBIDDEN_STATEMENT_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Grant,
    exp.Revoke,
    exp.Command,  # COPY, TRUNCATE, ...
)

# دوال SQL الخطرة (تنفيذ أوامر نظام، كتابة ملفات، ...)
_FORBIDDEN_FUNCTIONS = {
    "pg_read_file", "pg_write_file", "pg_read_binary_file",
    "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export",
    "copy",
    # اتصال خارجي/تنفيذ عن بُعد أو شلل الخدمة (فحص اختراق ما بعد PR #17)
    "dblink", "dblink_exec", "pg_sleep", "pg_terminate_backend",
    "pg_cancel_backend",
}


def validate_sql_ast(sql: str, allowed_views: list[str], max_rows: int) -> str:
    """تحقق AST كامل من استعلام SQL وإرجاع نسخة آمنة مضمونة.

    المدخل : sql (نص خام من النموذج)
    المخرج : استعلام آمن مع LIMIT مضمون (مُضاف عبر AST دائماً)
    الاستثناء: ValueError برسالة عربية واضحة عند أي انتهاك

    الضمانات (PR2):
      ✅ عبارة واحدة فقط — مكتشفة عبر AST (لا تُرفض ; داخل نصوص)
      ✅ الجذر SELECT أو WITH (CTE) أو UNION بين مشاهد مسموحة
      ✅ لا DML/DDL/MERGE/COPY/GRANT في أي مكان بما في ذلك داخل CTE
      ✅ لا SELECT INTO
      ✅ كل مصادر البيانات من allowed_views فقط (يتعامل مع CTE aliases)
      ✅ LIMIT مضمون عبر AST — يصمد مع تعليقات -- في نهاية رد النموذج
    """
    # 1. تنظيف أولي — إزالة تنسيق markdown والفواصل الزائدة
    sql = sql.strip()
    sql = re.sub(r"^```(?:sql)?\s*", "", sql, flags=re.IGNORECASE)
    sql = re.sub(r"\s*```$", "", sql)
    sql = sql.strip().rstrip(";")

    # 2. تحليل AST — نقطة الحقيقة الوحيدة (قبل أي فحص نصي)
    try:
        statements = sqlglot.parse(sql, dialect="postgres")
    except sqlglot.errors.ParseError as exc:
        raise ValueError(f"الحارس يرفض: خطأ في صياغة SQL — {exc}") from exc

    if not statements or statements[0] is None:
        raise ValueError("الحارس يرفض: لم يتمكن المحلل من فهم الاستعلام")

    # 3. رفض متعدد العبارات — عبر AST (لا يُخطئ ; داخل نصوص مثل 'أحمد;DROP')
    if len(statements) > 1:
        raise ValueError("الحارس يرفض: تم اكتشاف أكثر من عبارة SQL")

    stmt = statements[0]

    # 4. تحقق من نوع العبارة الجذر
    # UNION مقبول الآن بين المشاهد المسموحة (يحتاجه فريق القياس)
    if not isinstance(stmt, (exp.Select, exp.With, exp.Union)):
        raise ValueError(
            f"الحارس يرفض: نوع العبارة غير مسموح ({type(stmt).__name__}) — SELECT فقط"
        )

    # 5. رفض أي DML/DDL في أي مكان (بما في ذلك داخل CTE)
    for forbidden_type in _FORBIDDEN_STATEMENT_TYPES:
        node = stmt.find(forbidden_type)
        if node is not None:
            raise ValueError(
                f"الحارس يرفض: تم اكتشاف عبارة محظورة ({forbidden_type.__name__}) — "
                "النظام للقراءة فقط"
            )

    # 6. رفض SELECT INTO (كتابة إلى جدول)
    for select_node in stmt.find_all(exp.Select):
        if select_node.args.get("into"):
            raise ValueError("الحارس يرفض: SELECT INTO محظور — النظام للقراءة فقط")

    # 7. رفض الدوال الخطرة
    for func_node in stmt.find_all(exp.Anonymous):
        if func_node.name.lower() in _FORBIDDEN_FUNCTIONS:
            raise ValueError(
                f"الحارس يرفض: الدالة '{func_node.name}' محظورة"
            )

    # 8. جمع أسماء CTEs (aliases مقبولة كمصادر)
    cte_names: set[str] = set()
    for cte in stmt.find_all(exp.CTE):
        name = cte.alias_or_name
        if name:
            cte_names.add(name.lower())

    # 9. التحقق من مصادر البيانات (جداول/مشاهد)
    allowed_set = {v.lower() for v in allowed_views}
    for table_node in stmt.find_all(exp.Table):
        table_name = table_node.name.lower() if table_node.name else ""
        if not table_name:
            continue
        # CTE aliases مقبولة
        if table_name in cte_names:
            continue
        # تحقق من القائمة المسموحة
        if table_name not in allowed_set:
            raise ValueError(
                f"الحارس يرفض: المصدر '{table_name}' غير موجود في الكتالوج المسموح. "
                f"المسموح: {sorted(allowed_views)}"
            )

    # 10. ضمان LIMIT عبر AST — يصمد حتى لو انتهى رد النموذج بتعليق (--)
    limit_node = stmt.args.get("limit")
    if limit_node is None:
        # نضيف LIMIT عبر شجرة AST ثم نُعيد توليد النص — لا لصق نصي
        stmt = stmt.limit(max_rows)

    return stmt.sql(dialect="postgres")


# ---------------------------------------------------------------------------
# تنفيذ SQL — عبر دور بيان القارئ فقط
# ---------------------------------------------------------------------------

def execute_readonly(sql: str) -> tuple[list[dict[str, Any]], float]:
    """تنفيذ الاستعلام عبر دور القراءة فقط — يعيد (الصفوف، المدة بالثواني)."""
    settings = get_settings()
    started = time.perf_counter()
    with psycopg.connect(settings.odoo_database_url, connect_timeout=CONNECT_TIMEOUT) as conn:
        with conn.cursor() as cur:
            cur.execute(f"SET LOCAL statement_timeout = '{QUERY_TIMEOUT * 1000}'")
            cur.execute(sql)
            columns = [col.name for col in cur.description]
            rows = [dict(zip(columns, row, strict=False)) for row in cur.fetchall()]
    return rows, round(time.perf_counter() - started, 3)


# ---------------------------------------------------------------------------
# استخراج SQL من رد النموذج
# ---------------------------------------------------------------------------

def _extract_sql_from_response(content: str | list) -> str:
    """استخراج نص SQL من رد النموذج اللغوي بشكل دفاعي.

    المحتوى قد يكون نصاً (النماذج الكلاسيكية وmock) أو قائمة كتل
    (Gemini 3+ يعيد كتل محتوى قائمة) — تُجمَّع القطع النصية أولاً.
    """
    if not content:
        return ""
    if isinstance(content, list):
        pieces: list[str] = []
        for part in content:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                # كتل النص فقط (type=text أو بلا نوع) — كتل التفكير تُتجاهل
                part_type = part.get("type")
                text = part.get("text")
                if text and (part_type == "text" or part_type is None):
                    pieces.append(str(text))
        content = "\n".join(pieces)
    # إزالة تنسيق markdown إن وجد
    content = re.sub(r"```(?:sql)?\s*", "", content, flags=re.IGNORECASE)
    content = re.sub(r"```", "", content)
    # البحث عن أول SELECT أو WITH
    match = re.search(r"(WITH\s+|SELECT\s+)", content, re.IGNORECASE)
    if match:
        return content[match.start():].strip()
    return content.strip()


# ---------------------------------------------------------------------------
# عقدة وكيل SQL — نقطة الدخول الرئيسية في مخطط LangGraph
# ---------------------------------------------------------------------------

def sql_agent_node(state: AgentState) -> dict:
    """Release only checked rows, sanitized summaries and a literal-free SQL preview."""
    started = time.perf_counter()
    attempt = 0

    def trace(status, note, sql="", count=0):
        return [{
            "agent": SQL_AGENT_NAME, "status": status, "note": note, "sql": sql,
            "rows_count": count, "attempts": attempt, "prompt_version": PROMPT_VERSION,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }]

    try:
        gateway = query_gateway(state.get("tenant_id", ""))
        maximum = get_settings().sql_max_rows
        question = state.get("question", "")
        if state.get("policy_context"):
            question += "\nمعيار اللائحة: " + state["policy_context"]
        messages = gateway.prompt(question, maximum)
        try:
            instructions = effective_instructions(SQL_AGENT_NAME)
            if instructions:
                messages[0]["content"] += "\n" + redact_text(instructions)
        except Exception:
            pass
        llm = get_llm("sql")
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if attempt > 1:
                messages.append(build_repair_message("راجع المشاهد والأعمدة المسموحة.", attempt))
            response = llm.invoke(messages)
            query = _extract_sql_from_response(getattr(response, "content", response))
            try:
                result = gateway.execute(query, maximum)
            except ProjectionRejected:
                continue
            rows = result.rows
            lines = [f"عدد النتائج: {len(rows)}" if rows else "لم يتم العثور على صفوف مطابقة."]
            for row in rows[:10]:
                lines.append(" | ".join(f"{k}: {v}" for k, v in row.items()))
            return {
                "sql_query": result.preview, "query_results": rows,
                "rows_truncated": result.truncated, "answer": "\n".join(lines),
                "agent_trace": trace("done", "قراءة محكومة", result.preview, len(rows)),
            }
    except Exception:
        # Driver and model errors may contain raw values. Never echo them to a
        # later attempt, the graph, logs, stream or conversation history.
        pass
    return {
        "sql_query": "", "query_results": [], "rows_truncated": False,
        "answer": "اعتذر، تعذر تنفيذ الاستعلام ضمن الصلاحيات المتاحة.",
        "error": "query_unavailable",
        "agent_trace": trace("failed", "توقف الاستعلام دون عرض بيانات."),
    }
