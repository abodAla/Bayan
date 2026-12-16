"""وكيل المحلل — يحوّل النتائج الخام إلى رؤى واتجاهات ورسوم.

المسؤولية (وفق الوثيقة) — يُبنى في Sprint 3:
  1. قراءة نتائج SQL (state["query_results"]) واكتشاف نمطها:
     سلسلة زمنية؟ توزيع فئوي؟ مقارنة؟
  2. توليد تحليل عربي: اتجاه عام، قفزات لافتة، مقارنات بين الفترات
  3. اختيار نوع الرسم الأنسب (خطي/شريطي/دائري/مبعثر) وفق شكل البيانات
  4. إخراج مواصفة رسم ECharts متوافقة مع RTL (يستهلكها الـ frontend)

الوضع الحالي (Sprint 0): علبة موثّقة — تُملأ في Sprint 3.
"""

from app.agents.state import AgentState

ANALYST_AGENT_NAME = "analyst_agent"


def analyst_agent_node(state: AgentState) -> dict:
    """عقدة المحلل — تمرير آمن متوافق مع عقد Sprint 3 حتى استكمال المنطق الإحصائي.

    تحترم عقد السلسلة (sql_agent -> analyst_agent -> reporter_agent):
    إذا وُجدت إجابة أولية من عقدة سابقة لا تطمسها، وتعيد أثر التنفيذ وفق العقد.
    """
    output: dict = {
        "agent_trace": [
            {
                "agent": ANALYST_AGENT_NAME,
                "status": "done",
                "note": "تمرير النتائج إلى المُعِدّ (سقالة التحليل والرسوم — Sprint 3)",
            }
        ],
    }
    if not (state.get("answer") or "").strip():
        output["answer"] = (
            "وكيل المحلل هيكل جاهز — التحليل الإحصائي والرسوم قيد الاستكمال في Sprint 3."
        )
    return output
