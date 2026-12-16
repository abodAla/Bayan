"""هندسة أوامر الوكلاء — سجل تعريفات الوكلاء القابلة للتوجيه من الواجهة.

كل وكيل يملك توجيهات افتراضية مدروسة تُلحق ببرومبته الأساسي، ويمكن لمدير
المنصة تعديلها من واجهة الإعدادات دون لمس الكود. القواعد الصارمة للبرومبت
الأساسي (القراءة فقط، الاستناد للمصادر) لا تُلغى أبداً — التوجيهات تُضاف
فوقها لا مكانها.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentDefinition:
    """تعريف وكيل واحد في سجل هندسة الأوامر."""

    key: str
    name: str
    description: str
    default_instructions: str
    applies_to: str


DEFAULT_SUPERVISOR_INSTRUCTIONS = (
    "أجب عن الأسئلة العامة بإيجاز ووضوح بالعربية الفصحى (ثلاث جمل أو أقل)، "
    "وعرّف بنفسك بأنك المشرف على وكلاء بيان. اذكر قدرات النظام الفعلية: "
    "استعلام بيانات الجامعة، والإجابة الموثقة من اللوائح، والتحليل والتقارير. "
    "لا تَعِد بقدرات غير موجودة، ووجّه المستخدم لصياغة سؤاله كاستفسار محدد "
    "عندما يحتاج طلبه بيانات أو لوائح."
)

DEFAULT_SQL_INSTRUCTIONS = (
    "اجعل الاستعلامات بسيطة ومباشرة، ورتّب النتائج تنازلياً عند السؤال عن "
    "الأعلى أو الأكبر. استخدم أسماء أعمدة عربية قصيرة عبر AS عند إرجاع "
    "الأعداد (مثل students_count)، وفضّل COUNT(*) وSUM وAVG عند طلب الإجماليات "
    "والمتوسطات، ولا تُعِد أعمدة لم يطلبها السؤال."
)

DEFAULT_RAG_INSTRUCTIONS = (
    "التزم بالاستناد الحرفي للمقاطع المسترجعة واذكر اسم اللائحة ورقم المادة "
    "عند توفرهما. اجعل الإجابة من ثلاث جمل أو أقل ما لم يطلب المستخدم "
    "التفصيل، وابدأ بالجواب المباشر ثم الشرط أو النسبة."
)

DEFAULT_ANALYST_INSTRUCTIONS = (
    "استخرج المؤشرات الإحصائية والاتجاهات بدقة من النتائج المتاحة فقط دون استحداث أرقام، "
    "ونبّه المستخدم بوضوح عند رصد قيم شاذة (Outliers)، واختر نوع الرسم البياني الأنسب "
    "(شريطي للفئات، خطي للسلاسل الزمنية، دائري للنسب)."
)

DEFAULT_REPORTER_INSTRUCTIONS = (
    "ابدأ الإجابة بالجواب المباشر ثم التفصيل بلغة عربية رسمية موجزة. "
    "اذكر عدد النتائج والمصادر عند وجودها، ولا تكرر محتوى الجدول نصاً — "
    "أشر إليه إشارة موجزة فقط."
)

AGENT_INSTRUCTIONS_REGISTRY: dict[str, AgentDefinition] = {
    "supervisor": AgentDefinition(
        key="supervisor",
        name="المشرف",
        description="يوجّه الأسئلة للوكلاء ويجيب مباشرة عن الاستشارات العامة (تحيات، هوية، قدرات)",
        default_instructions=DEFAULT_SUPERVISOR_INSTRUCTIONS,
        applies_to="برومبت التوجيه والإجابة المباشرة",
    ),
    "sql_agent": AgentDefinition(
        key="sql_agent",
        name="وكيل SQL",
        description="يحوّل السؤال العربي إلى استعلام قراءة فقط فوق العروض الذكية",
        default_instructions=DEFAULT_SQL_INSTRUCTIONS,
        applies_to="رسالة النظام في برومبت توليد SQL",
    ),
    "rag_agent": AgentDefinition(
        key="rag_agent",
        name="وكيل الاسترجاع",
        description="يجيب الموثق من اللوائح والسياسات مع الاستشهاد بالمصدر",
        default_instructions=DEFAULT_RAG_INSTRUCTIONS,
        applies_to="رسالة النظام في برومبت الإجابة الموثقة",
    ),
    "analyst_agent": AgentDefinition(
        key="analyst_agent",
        name="وكيل المحلل",
        description="يستخرج المؤشرات الإحصائية والاتجاهات والقيم الشاذة ويحدد مواصفة الرسم البياني",
        default_instructions=DEFAULT_ANALYST_INSTRUCTIONS,
        applies_to="برومبت القراءة التحليلية واكتشاف الأنماط",
    ),
    "reporter_agent": AgentDefinition(
        key="reporter_agent",
        name="المُعِدّ",
        description="يجمع مخرجات الوكلاء في إجابة عربية نهائية موثقة",
        default_instructions=DEFAULT_REPORTER_INSTRUCTIONS,
        applies_to="برومبت الصياغة النهائية",
    ),
}


def agent_keys() -> list[str]:
    """المفاتيح المعتمدة بترتيب ثابت."""
    return list(AGENT_INSTRUCTIONS_REGISTRY)
