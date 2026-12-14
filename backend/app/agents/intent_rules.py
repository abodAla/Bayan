"""Conservative Arabic intent features; never an authorization boundary."""

import re
import unicodedata

from app.agents.contracts import OutputFormat
from app.schemas.analytics import ChartType

_TRANSLATION = str.maketrans(
    "أإآٱى٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "ااااي01234567890123456789",
)


def normalize_intent(text: str) -> str:
    """Normalize only for classification; preserve original user wording for agents."""
    text = unicodedata.normalize("NFKC", text).translate(_TRANSLATION)
    text = "".join(
        char for char in text
        if char != "ـ" and unicodedata.category(char) not in ("Mn", "Cf")
    )
    return " ".join(text.casefold().split())


_WRITE = re.compile(
    r"(?:^|[\s،؛.!؟:])(?:احذف|امسح|اسقط|افرغ|فرغ|دمر|اتلف|"
    r"عدل|غير|اضف|حدث|ادرج|انشئ|انشي|سجل|احفظ|ارفع|استبدل|"
    r"الغ|الغي|احجب|امنح|اسحب|عطل)\s+"
    r"(?:جميع\s+|كل\s+|رقم\s+|بيانات\s+)?"
    r"(?:جدول|قاعدة|سجل|سجلات|بيانات|طالب|طلاب|موظف|عميل|شحنة|طلب|"
    r"فاتورة|حساب|صلاحية|صلاحيات|راتب|هاتف|رقم|مستند|وثيقة|ملف)"
    r"|(?:اريد|ارغب|قم ب|نفذ)\s*(?:حذف|تعديل|اضافة|تحديث|ادراج|"
    r"انشاء|الغاء|اسقاط|تفريغ)\s+"
    r"|\b(?:drop\s+table|alter\s+table|create\s+table|delete\s+from|"
    r"insert\s+into|update\s+\w+\s+set|truncate\s+table|grant\s+|"
    r"revoke\s+|merge\s+into|copy\s+\w+\s+from)\b"
)

_POLICY = re.compile(
    r"لائح[هة]|لوائح|سياس[هة]|سياسات|تعليمات|شروط|دليل\s+الاجراءات|"
    r"وثائق|مستندات|مستند|الانظمة|(?:حسب|وفق|بحسب)\s+النظام|"
    r"المسموح|المسموحة"
)
_POLICY_DATA = re.compile(
    r"(?:من|قائمة|اعرض|اذكر|اظهر|حدد|استخرج)\s+"
    r"(?:الطلاب|الطالبات|طلاب|طالبات|الموظفين|الموظفون|موظفي|"
    r"العملاء|الشحنات|الطلبات|المخالفين|المتجاوزين|المتأخرين|المتاخرين)"
    r"|(?:الطلاب|الموظفين|العملاء|الشحنات|الطلبات)\s+"
    r"(?:الذين|المتجاوزين|المخالفين|المعنيين|المعرضون|المقيدين|المسجلين)"
    r"|(?:كم|ما)\s+عدد\s+(?:الطلاب|الموظفين|الطلبات|الشحنات|العملاء)"
    r"[^؟?؛.]{0,60}(?:حاليا|المقيدين|المسجلين|المتجاوزين|المخالفين)"
    r"|(?:حلل|قارن|احسب)\s+(?:المخالفين|المتجاوزين|المتاخرين)"
    r"|(?:الغرامة|الغرامه|التكلفة|التكلفه)\s+التقديرية"
    r"|(?:الشحنات|الطلبات)\s+المخالفة"
)
_OUTLIER = re.compile(
    r"شذوذ|شاذ[هة]?|قيم\s+(?:ال)?متطرف[هة]|قيم\s+غير\s+(?:ال)?معتاد[هة]|"
    r"اكتشف\s+الانحرافات|outlier|anomal(?:y|ies)|\biqr\b"
)
_CHART_TYPES: dict[ChartType, re.Pattern[str]] = {
    "line": re.compile(r"(?:رسم|مخطط|بياني)\s+(?:خطي|الخط[ي]?)|\bline\s+chart\b"),
    "bar": re.compile(r"اعمد[هة]|(?:رسم|مخطط)\s+(?:شريطي|شريطيه)|\bbar\s+chart\b"),
    "pie": re.compile(r"دائري|دائريه|\bpie\s+chart\b"),
    "scatter": re.compile(r"مبعثر|تشتت|مخطط\s+نقطي|\bscatter(?:\s+plot)?\b"),
    "histogram": re.compile(r"مدرج\s+تكراري|توزيع\s+تكراري|\bhistogram\b"),
}
_CHART = re.compile(
    r"رسم[ا]?\s+بياني[ا]?|رسوم\s+بياني[هة]|مخطط[ا]?\s+بياني[ا]?|"
    r"ارسم|تصوير\s+بياني|\bcharts?\b|\bplot\b"
)
_ANALYSIS = re.compile(
    r"قارن|مقارن[هة]|تحليل|حلل|اتجاه|تطور|تغير|"
    r"رسم\s+بياني|رسوم\s+بيانية|مخطط\s+بياني|توزيع\s+احصائي|"
    r"لماذا|السبب|نمو\s+|نسبة\s+التغير|نسبة\s+مساهمة|حصة\s+كل|"
    r"نسبة\s+كل|النسب\s+المئوية|correlation|trend|outlier"
)
_REPORT = re.compile(r"تقرير|ملخص\s+شامل|صيغة\s+رسمية|(?:صدّر|صدر|تصدير)")
_AMBIGUOUS = re.compile(
    r"^(?:من\s+افضل\s+(?:الطلاب|الموظفين|العملاء)|"
    r"(?:ارني|اعرض)\s+(?:معلومات|بيانات)\s+(?:الطلاب|الموظفين|العملاء)|"
    r"وين\s+الفلوس|كيف\s+الوضع|حلل\s+البيانات|اعمل\s+تقرير|"
    r"اريد\s+تقرير|تقرير|تحليل|ملخص|قارن|رسم\s+بياني)[\s؟?.!،]*$"
)
_REFERENCE = re.compile(
    r"^(?:و?كم\s+منهم|و?منهم|و?ماذا\s+عنهم|و?ماذا\s+عن\s+"
    r"(?:السنة|الشهر|الفترة)\s+(?:الماضية|السابقة)|"
    r"نفس\s+(?:التقرير|التحليل|النتيجة)|قارنها|حللها|اعرضها|صدرها)"
)
_REPORT_ONLY_REFERENCE = re.compile(r"^(?:نفس\s+|قارنها|حللها|اعرضها|صدرها)")


def write_requested(text: str) -> bool:
    return bool(_WRITE.search(normalize_intent(text)))


def policy_requested(text: str) -> bool:
    return bool(_POLICY.search(normalize_intent(text)))


def hybrid_requested(text: str) -> bool:
    normalized = normalize_intent(text)
    return bool(_POLICY.search(normalized) and _POLICY_DATA.search(normalized))


def outlier_requested(text: str) -> bool:
    return bool(_OUTLIER.search(normalize_intent(text)))


def chart_preferences(text: str) -> tuple[ChartType, ...]:
    normalized = normalize_intent(text)
    return tuple(kind for kind, pattern in _CHART_TYPES.items() if pattern.search(normalized))


def chart_requested(text: str) -> bool:
    return bool(_CHART.search(normalize_intent(text)) or chart_preferences(text))


def analysis_requested(text: str) -> bool:
    normalized = normalize_intent(text)
    return bool(
        _ANALYSIS.search(normalized) or _OUTLIER.search(normalized) or chart_requested(text)
    )


def report_requested(text: str) -> bool:
    return bool(_REPORT.search(normalize_intent(text))) or requested_format(text) != "chat"


def ambiguous_request(text: str) -> bool:
    return not text.strip() or bool(_AMBIGUOUS.fullmatch(normalize_intent(text)))


def requested_format(text: str) -> OutputFormat:
    normalized = normalize_intent(text)
    if re.search(r"\bpdf\b|بي دي اف", normalized):
        return "pdf"
    if re.search(r"\bxlsx\b|\bexcel\b|اكسل|اكسيل", normalized):
        return "xlsx"
    if re.search(r"\bcsv\b", normalized):
        return "csv"
    return "chat"


def is_reference(text: str) -> bool:
    return bool(_REFERENCE.search(normalize_intent(text)))


def resolve_reference(question: str, history: list | None) -> str | None:
    """Re-query from user wording, never trust a previous assistant's facts.

    A request to reuse/export a specific prior result needs server-side storage.
    No result ID or prior result ownership is inferred from client history.
    """
    if not is_reference(question):
        return question
    if _REPORT_ONLY_REFERENCE.search(normalize_intent(question)):
        return None
    for turn in reversed(history or []):
        if not isinstance(turn, dict) or turn.get("role") != "user":
            continue
        previous = turn.get("content")
        if not isinstance(previous, str) or not previous.strip():
            continue
        if (
            is_reference(previous) or ambiguous_request(previous)
            or write_requested(previous)
            or not re.search(
                r"كم|عدد|مجموع|متوسط|قائمة|اعرض|اذكر|قارن|تحليل|لائحة|سياسة|شروط",
                previous,
            )
        ):
            return None
        return f"{previous.strip()[:1000]}\nمتابعة المستخدم: {question.strip()}"
    return None
