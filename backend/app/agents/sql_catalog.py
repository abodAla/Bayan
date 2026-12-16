"""كتالوج المشاهد — العقد المجمد بين وكيل SQL وطبقة التهيئة وكل المستهلكين.

هذا الملف **عقد دستوري** (بمعنى ADR-004): الأنواع والتوقيع أدناه مجمدة —
يتفق كل من وكيل SQL (v1: التنفيذ الثابت أدناه) وطبقة التهيئة الذكية
(v2: الفهرس الدلالي المولَّد من استبطان القاعدة) على إرجاع هذه الأنواع
حرفيًا من هذه الواجهة، ويُثبت الالتزام باختبارات العقد في
backend/tests/test_catalog_contract.py (لا تُعدَّل إلا بقرار القائد التقني).

القاعدة:
  - الوكيلات تستدعي get_catalog() وتقرأ ما يعود — لا تعرف من أين جاء.
  - v1 (هذا الملف): بيانات ثابتة فوق مشاهد القاعدة التجريبية الموحدة.
  - v2 (مُوصَّل بإغلاق #7): نفس الأنواع من فهرس دلالي مولَّد (pgvector عبر
    التهيئة الذكية) — التبديل إعداد لا كود: CATALOG_SOURCE=semantic_v2،
    وأي فشل يرتد آمنًا إلى v1 (راجع ADR-006).

لا يُخزن في هذا الكتالوج أي SQL — فقط أوصاف المشاهد وأعمدتها ومفاهيمها العربية.
"""

import logging
from dataclasses import dataclass

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CatalogColumn:
    """عمود واحد في مشهد من مشاهد الكتالوج."""

    name: str        # اسم العمود كما في قاعدة البيانات
    type: str        # النوع التقريبي (نص/رقم/تاريخ ...)
    description: str  # وصف عربي موجز لدلالة العمود


@dataclass(frozen=True)
class CatalogEntry:
    """مشهد واحد جاهز للاستعلام الآمن — وحدة الكتالوج الكاملة."""

    view: str                   # اسم المشهد في قاعدة البيانات (v_...)
    description: str            # الوصف العربي (من COMMENT ON VIEW)
    columns: tuple[CatalogColumn, ...]  # الأعمدة بترتيب المشهد
    concepts: tuple[str, ...]   # مفاهيم عربية مفتاحية لمطابقة أسئلة المستخدم
    source: str = "static_v1"   # تشخيصي فقط: مصدر هذا الإدخال (static_v1 / semantic_v2)


# ---------------------------------------------------------------------------
# v1 — التنفيذ الثابت فوق مشاهد القاعدة التجريبية الموحدة (ADR-001)
# الأعمدة مطابقة حرفيًا لتعريفات database/university_demo/03_views_and_reader.sql
# ---------------------------------------------------------------------------

_STUDENT_PROFILE = CatalogEntry(
    view="v_student_profile",
    description=(
        "بيان: الملف الشخصي للطالب — رقم القيد والاسم والتواصل والبرنامج والدفعة"
    ),
    columns=(
        CatalogColumn("student_id", "رقم", "المعرّف الداخلي للطالب"),
        CatalogColumn("roll_number", "نص", "رقم القيد الجامعي (مثال YUxxxxxxx)"),
        CatalogColumn("student_name", "نص", "الاسم الكامل للطالب"),
        CatalogColumn("email", "نص", "البريد الإلكتروني"),
        CatalogColumn("phone", "نص", "رقم الهاتف"),
        CatalogColumn("city", "نص", "المدينة"),
        CatalogColumn("program_name", "نص", "اسم البرنامج الأكاديمي (مثال: علوم الحاسوب)"),
        CatalogColumn("batch_name", "نص", "الدفعة (سنة القبول)"),
        CatalogColumn("gender", "نص", "الجنس (ذكر / أنثى)"),
    ),
    concepts=("طالب", "طلاب", "ملف الطالب", "قيد", "رقم القيد", "اسم", "بريد", "هاتف",
              "مدينة", "برنامج", "دفعة", "جنس", "ذكر", "أنثى"),
)

_FEES_SUMMARY = CatalogEntry(
    view="v_fees_summary",
    description="بيان: ملخص الرسوم والمتأخرات لكل طالب",
    columns=(
        CatalogColumn("roll_number", "نص", "رقم القيد الجامعي"),
        CatalogColumn("student_name", "نص", "اسم الطالب"),
        CatalogColumn("program_name", "نص", "اسم البرنامج الأكاديمي"),
        CatalogColumn("total_amount", "رقم", "إجمالي الرسوم المستحقة"),
        CatalogColumn("total_paid", "رقم", "إجمالي ما سُدِّد فعليًا"),
        CatalogColumn("outstanding", "رقم", "المتأخرات المتبقية غير المسددة"),
    ),
    concepts=("رسوم", "رسوم دراسية", "سداد", "مسدد", "مدفوع", "متأخر", "متأخرات",
              "مديون", "دين", "متبقي", "مالي", "التزام مالي"),
)

_PROGRAM_STATS = CatalogEntry(
    view="v_program_stats",
    description="بيان: إحصاءات الطلاب لكل برنامج ودفعة — العدد الكلي وتوزيعه حسب الجنس",
    columns=(
        CatalogColumn("program_code", "نص", "رمز البرنامج (مثال CS)"),
        CatalogColumn("program_name", "نص", "اسم البرنامج الأكاديمي"),
        CatalogColumn("batch_name", "نص", "الدفعة (سنة القبول)"),
        CatalogColumn("student_count", "رقم", "عدد الطلاب في البرنامج والدفعة"),
        CatalogColumn("male_count", "رقم", "عدد الذكور"),
        CatalogColumn("female_count", "رقم", "عدد الإناث"),
    ),
    concepts=("إحصاء", "إحصائية", "عدد", "كم", "توزيع", "برنامج", "برامج", "كلية",
              "دفعة", "دفعات", "ذكر", "أنثى", "نسبة", "تعداد"),
)

_CATALOG_V1: tuple[CatalogEntry, ...] = (
    _STUDENT_PROFILE,
    _FEES_SUMMARY,
    _PROGRAM_STATS,
)


def _semantic_v2_entries(
    allowed_views: list[str] | None,
    *,
    tenant_id: str | None = None,
) -> list[CatalogEntry] | None:
    """قراءة مشاهد Catalog v2 من فهرس pgvector — أو ``None`` للارتداد الآمن إلى v1.

    الاستيراد مؤجَّل عمدًا (داخل الدالة) لتفادي دورة استيراد مع طبقة التهيئة
    التي تستورد أنواع هذا العقد، ولإبقاء تحميل psycopg/pgvector بعيدًا عن
    استيراد الوحدة — ``get_catalog`` تبقى خفيفة في CI بلا قاعدة بيانات.

    ``tenant_id`` (إغلاق النفق — ADR-009): كتالوج المستأجر نفسه الذي فعّل
    التهيئة، بدل المستأجر العام الواحد في الإعدادات. غيابه يحافظ على السلوك
    التاريخي (``CATALOG_TENANT_ID``).
    """
    try:
        from app.services.onboarding.catalog import (
            CatalogBuildOptions,
            SemanticCatalogV2Provider,
        )
        from app.services.onboarding.indexing import PgVectorSemanticRepository

        settings = get_settings()
        effective_tenant = str(tenant_id or "").strip() or settings.catalog_tenant_id
        provider = SemanticCatalogV2Provider(
            repository=PgVectorSemanticRepository(),
            options=CatalogBuildOptions(
                tenant_id=effective_tenant,
            ),
        )
        return provider.get_catalog(allowed_views=allowed_views)
    except Exception:  # noqa: BLE001 — العقد: أي فشل يرتد إلى v1 بلا كسر الوكيل
        logger.warning(
            "تعذّر قراءة الكتالوج الدلالي v2 (pgvector) — الارتداد الآمن إلى v1",
            exc_info=True,
        )
        return None


def get_catalog(
    allowed_views: list[str] | None = None,
    *,
    tenant_id: str | None = None,
) -> list[CatalogEntry]:
    """إرجاع مشاهد الكتالوج الجاهزة للاستعلام الآمن.

    المعاملات:
        allowed_views: قصر النتيجة على هذه المشاهد حصرًا (فتحة الأدوار RBAC —
                       تفعيلها مع نظام الأدوار عبر عضوية المستخدم).
                       None يعني كل المشاهد المعتمدة.
        tenant_id: كتالوج هذا المستأجر تحديدًا (إغلاق النفق — ADR-009)؛
                   يُستخدم في مساري semantic_v2 وauto، ويحل محل
                   ``CATALOG_TENANT_ID`` العام عند تمريره.

    الضمانات (مجمدة):
        - الترتيب ثابت دائمًا (نفس ترتيب القاعدة أعلاه).
        - استدعاء بلا معامل يعيد كل المشاهد المعتمدة.
        - الأسماء غير المعروفة تُتجاهل بصمت (فلترة لا خطأ).

    المصدر (إغلاق #7 + ADR-009 — التبديل إعداد لا كود):
        - ``CATALOG_SOURCE=static_v1``: القائمة الثابتة حصرًا.
        - ``CATALOG_SOURCE=semantic_v2``: فهرس التهيئة الذكية للمستأجر؛
          وأي فشل اتصال يرتد آمنًا إلى v1 الثابتة أدناه بلا كسر.
        - ``CATALOG_SOURCE=auto`` (الافتراضي — إغلاق النفق): لكل مستأجر
          كتالوجه الدلالي إن كان له فهرس مفعّل، وإلا المشاهد الثابتة v1 —
          فلا يحتاج مسؤول نشر لتعديل متغير بيئة بعد كل تهيئة مؤسسة.
    """
    source = str(get_settings().catalog_source).strip().lower()
    if source in ("semantic_v2", "auto"):
        entries = _semantic_v2_entries(allowed_views, tenant_id=tenant_id)
        if source == "semantic_v2":
            # الوضع الصريح: فشل القراءة فقط هو ما يُرتد معه إلى v1
            if entries is not None:
                return entries
        elif entries:
            # الوضع التلقائي: مستأجر بفهرس مفعّل ← كتالوجه الدلالي؛
            # لا فهرس (قائمة فارغة) أو فشل قراءة ← v1 الثابتة
            return entries
    if allowed_views is None:
        return list(_CATALOG_V1)
    allowed = set(allowed_views)
    return [entry for entry in _CATALOG_V1 if entry.view in allowed]
