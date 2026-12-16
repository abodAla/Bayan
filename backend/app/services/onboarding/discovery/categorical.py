"""فهرس القيم الفئوية — عيّنة قيم مميزة محدودة للأعمدة القابلة للتصنيف.

توصية التقرير (الفصل السادس — أعلى مضاعف دقة): أسئلة المستخدمين تحمل
قيم أعمدة فعلية («طلاب تعز»، «علوم الحاسوب»، «ذكر»)؛ فهرسة هذه القيم
داخل مدخل العمود الدلالي تجعل البحث الدلالي وبرومبت وكيل SQL يطابقان
القيمة الحقيقية بدل التخمين — ويُغلق أكبر فجوة دقة (filter/join).

الضمانات الحتمية (نفس مبادئ PR-1 — Zero-LLM، قراءة فقط):
  - استعلام واحد لكل عمود مؤهل: ``SELECT DISTINCT ... LIMIT (حد+1)``؛
    تجاوز الحد = عمود نص حر مرتفع التمايز ← يُتخطى بلا تخزين.
  - فشل أي عمود (صلاحية/مهلة/خطأ) يُتخطى بصمت — العيّنة لا تعطل الاستبطان.
  - ترتيب القيم مفروض (فرز بنيوي) — نفس القاعدة ينتج نفس الفهرس دوماً.
  - قيم تحمل ملامح SQL أو أسار اتصال تُحظر قبل الفهرسة (توافق مدقق
    ``validate_safe_semantic_payload`` الذي يرفض نص SELECT/CREATE VIEW).
  - البصمات البنيوية للعمود لا تتأثر — القيم بيانات لا بنية.
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping, Sequence

# ---------------------------------------------------------------------------
# الحدود المضبوطة — حماية الأداء واتساق الأحجام
# ---------------------------------------------------------------------------

#: حد القيم المميزة لاعتبار العمود فئوياً (+1 كحراس: تجاوز العدد = نص حر).
CATEGORICAL_DISTINCT_LIMIT = 200

#: عدد القيم المخزنة فعلياً في الفهرس لكل عمود.
CATEGORICAL_INDEXED_VALUES = 30

#: عدد القيم الظاهرة في النص القابل للبحث (دمج في التضمين).
CATEGORICAL_SEARCHABLE_VALUES = 20

#: عدد القيم الملحقة بوصف العمود في برومبت وكيل SQL.
CATEGORICAL_PROMPT_VALUES = 8

#: عدد قيم الأعمدة المنضمة إلى مفاهيم المشهد (ترشيح المشهد المرشح).
CATEGORICAL_CONCEPT_VALUES = 12

#: أقصى طول لقيمة واحدة مقبولة (القيم الأطول نص حر غالباً).
CATEGORICAL_VALUE_MAX_LEN = 120

#: تخطي عيّن الجداول الضخمة إحصائياً (المشاهد بلا إحصاء يعتمد المهلة وحدها).
CATEGORICAL_MAX_ROW_COUNT = 250_000

# كلمات إنجليزية تلوّث ملامح SQL — تُحظر كقيمة مفهرسة (سلامة الفهرس أولاً).
_UNSAFE_VALUE_PATTERN = re.compile(
    r"(?i)\b(?:select|from|where|insert|update|delete|drop|create|alter|grant|revoke|union|"
    r"table|view|join|having|declare|exec|execute)\b|;|--|\bpassword\b|postgres(?:ql)?://",
)

# أنواع الأعمدة المؤهلة للعيّنة: النصية وما شابهها (المفاتيح تُفحص كغيرها —
# قيم فئوية صغيرة عموماً)؛ الأنواع المركبة/الشبكية/الثنائية مستبعدة صراحة.
_INELIGIBLE_TYPE_MARKERS = (
    "json", "xml", "uuid", "bytea", "inet", "cidr", "macaddr",
    "point", "line", "lseg", "box", "path", "polygon", "circle",
    "geography", "geometry", "array", "tsvector", "tsquery", "money",
    "bit(", "varbit", "bytea", "interval", "timestamp", "timestamptz",
    "date", "time(", "timetz", "smalldatetime",
)
_ELIGIBLE_TYPE_MARKERS = ("char", "text", "citext")


def is_categorical_candidate(
    *,
    data_type: str,
    primary_key: bool = False,
) -> bool:
    """هل العمود مرشح لعيّنة القيم الفئوية؟ حتمي وبلا اتصال."""
    dt = str(data_type or "").strip().lower()
    if not dt:
        return False
    if any(marker in dt for marker in _INELIGIBLE_TYPE_MARKERS):
        return False
    if any(marker in dt for marker in _ELIGIBLE_TYPE_MARKERS):
        return True
    # الأنواع المعرفة من المستخدم (USER-DEFINED) غالباً أنواع تعداد فئوية.
    return "user-defined" in dt


def clean_categorical_values(
    raw_values: Sequence[Any],
    *,
    limit: int = CATEGORICAL_INDEXED_VALUES,
) -> list[str]:
    """تنظيف قيم العيّنة وتفرزها حتمياً وتحدّها — بلا اتصال ولا شفاهية.

    القيم المرفوضة: الفارغة، الطويلة جداً، حاملة ملامح SQL أو الأسرار.
    الفرز البنيوي يضمن أن نفس العيّنة تنتج نفس الفهرس دائماً.
    """
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        if raw is None:
            continue
        value = str(raw).strip()
        if not value or len(value) > CATEGORICAL_VALUE_MAX_LEN:
            continue
        if _UNSAFE_VALUE_PATTERN.search(value):
            continue
        if value not in seen:
            seen.add(value)
            cleaned.append(value)
    return sorted(cleaned)[: max(0, int(limit))]


def categorical_probe_sql(
    *,
    schema_name: str,
    table_name: str,
    column_name: str,
    limit: int = CATEGORICAL_DISTINCT_LIMIT + 1,
) -> tuple[str, tuple[()]]:
    """استعلام العيّنة الآمن — معرفات مقتبسة والمعاملات فارغة دوماً."""
    quoted = '"{}"'.format(
        str(column_name).replace('"', '""')
    )
    qualified = '"{}"."{}"'.format(
        str(schema_name).replace('"', '""'),
        str(table_name).replace('"', '""'),
    )
    sql = (
        f"SELECT DISTINCT {quoted} FROM {qualified} "
        f"WHERE {quoted} IS NOT NULL LIMIT {int(limit)}"
    )
    return sql, ()


def sample_objects_categorical_values(
    cursor: Any,
    objects: Sequence[Mapping[str, Any]],
    *,
    deadline: float | None = None,
    row_count_cap: int = CATEGORICAL_MAX_ROW_COUNT,
) -> int:
    """تعزيز الكائنات الخام بحقول ``categorical_values`` — يعيد عدد الأعمدة المعززة.

    يُستدعى داخل جلسة الاستبطان نفسها (قراءة فقط، مهلة بيان مفروضة من
    إعدادات الاتصال). أي فشل فردي يُتخطى بصمت: العيّنة تحسين تدريجي لا عائق.
    انتهاء المهلة الكلية يوقف العيّنة المتبقية فقط — الاستبطان نفسه مكتمل.
    """
    enriched_columns = 0
    for obj in objects:
        if deadline is not None and time.monotonic() >= deadline:
            break
        schema_name = str(obj.get("schema") or "")
        table_name = str(obj.get("name") or "")
        if not schema_name or not table_name:
            continue
        row_count = obj.get("approximate_row_count")
        if row_count is not None:
            try:
                if int(row_count) > int(row_count_cap):
                    continue
            except (TypeError, ValueError):
                pass

        for column in obj.get("columns", []):
            if not is_categorical_candidate(
                data_type=str(column.get("data_type") or ""),
            ):
                continue
            try:
                probe_sql, _params = categorical_probe_sql(
                    schema_name=schema_name,
                    table_name=table_name,
                    column_name=str(column.get("name") or ""),
                )
                cursor.execute(probe_sql)
                rows = cursor.fetchall()
            except Exception:  # noqa: BLE001 — العيّنة لا تعطل الاستبطان أبداً
                continue
            if not rows:
                continue
            values = [row[0] for row in rows if row and row[0] is not None]
            if len(values) > CATEGORICAL_DISTINCT_LIMIT:
                continue  # نص حر مرتفع التمايز — ليس فئوياً
            cleaned = clean_categorical_values(values)
            if cleaned:
                column["categorical_values"] = cleaned
                enriched_columns += 1
    return enriched_columns
