# ADR-011: تجميد عقود Sprint 3 وسقالة العمل المتوازي ومواءمة وثيقة التخرج

**الحالة:** مقبول  
**التاريخ:** ديسمبر 2026  
**السياق:** تهيئة المستودع لانطلاق Sprint 3 بالتوازي بين مسارات الفريق (وكيل المحلل والأمان / وكيل التقارير والتصدير / تنسيق القائد والتهيئة) بما يطابق الفصول 3 و4 من وثيقة التخرج (`Bayan-Documentation`).

---

## الملخص

أربعة قرارات تنفيذية تمنع تضارب الدمج بين فروع أعضاء الفريق على الملفات الدستورية المحمية (`ADR-004`) وتضمن التطابق الحرفي مع حالات الاستخدام السبع (`UC-01`..`UC-07`) والمتطلبات الوظيفية (`FR-01`..`FR-29`) في وثيقة التخرج:

1. **تجميد عقود التحليل والرسوم البيانية (`OutlierItem`، `AnalysisPayload`، `ChartPayload`)** في كلٍّ من الخلفية (`schemas/chat.py`، `core/events.py`، `agents/state.py`) والواجهة الأمامية (`frontend/src/types/index.ts`)، مع فحص آلي يمنع أي انحراف بين اللغتين في `test_repo_readiness.py`.
2. **توصيل السلسلة التحليلية مسبقاً في المخطط (`sql_agent -> analyst_agent -> reporter_agent`)** داخل `graph.py` و `supervisor.py`، وإدراج `analyst_agent` في سجل هندسة الأوامر (`agent_instructions/registry.py`)، مع سقالة تمرير آمنة في `analyst_agent.py` لا تطمس الإجابات الأولية حتى يستكمل مسؤول المسار منطقه الإحصائي.
3. **حجز وتوصيل موجهات Sprint 3 مسبقاً في `api/v1/router.py`** (`/users` لـ `UC-04`، و`/audit` لـ `UC-06`، و`/reports` لـ `UC-03` / `FR-24`) حتى يعمل كل عضو في ملف نقطة النهاية المخصص له دون تعديل `router.py`.
4. **إغلاق النواقص التأسيسية الموروثة قبل التفرع:**
   - تطبيق المشهدين الماليين الإضافيين (`04_views.sql`) ضمن `make dev-db` وفحصهما في `verify.sh`.
   - حفظ نص `sql_query` الفعلي في سجل المحادثة عبر مسار البث المتدفق (`stream.py`) أسوةً بمسار `/chat`.
   - توحيد دلالات حساب `retry_after` وفحص تجاوز الحد في محدد معدل الطلبات عبر Redis (`ratelimit.py`) لتطابق مخزن الذاكرة.
   - تفعيل قبول ملفات PDF النصية في عميل وواجهة المستندات (`documents-api.ts` و `DocumentsSettingsTab.tsx`) ومواءمة صلاحيات الرفع مع الأدوار المؤسسية المعتمدة في `ADR-009`.

---

## الدوافع

- **منع التعارض على الملفات المشتركة:** وفق `ADR-004` و `CONTRIBUTING.md`، تعديل `state.py` أو `events.py` أو `graph.py` أو `router.py` أو `schemas/chat.py` محظور في فروع الأعضاء. تجميد عقود `analysis` و `chart` وحواف المخطط قبل فتح الفروع يمكّن مسؤول وكيل التحليل ومسؤول وكيل التقارير من العمل بالتوازي التام.
- **الالتزام الصارم بنطاق وثيقة التخرج:** مراجعة الفصول 3 و4 من `Bayan-Documentation` أكدت أن المتبقي لإغلاق مصفوفة التتبع (`sec8_traceability.tex`) هو: السلسلة التحليلية وكشف الشواذ وتصدير التقارير (`UC-03`, `FR-21..25`)، إدارة المستخدمين والأدوار (`UC-04`, `FR-02, FR-04`)، سجل التدقيق الشامل (`UC-06`, `FR-05, FR-26`)، وربط مصدر PostgreSQL الخاص بالمؤسسة مع التصنيف الأمني الرباعي (`UC-05, UC-07`, `FR-28, FR-29`) — مع إبقاء مهايئات الأنظمة الخارجية خارج النطاق كما نص جدول قيود النظام في الفصل الثالث.

---

## العقود المجمدة لـ Sprint 3

### 1) حقول `AgentState` المضافة (`backend/app/agents/state.py`)

| الحقل | الكاتب | المستهلك | النوع |
|---|---|---|---|
| `analysis` | `analyst_agent` | `reporter_agent`، `chat.py`، `stream.py` | `dict[str, Any]` يطابق `AnalysisPayload` |
| `chart` | `analyst_agent` | `reporter_agent`، `chat.py`، `stream.py` | `dict[str, Any]` يطابق `ChartPayload` |
| `report` | `reporter_agent` | `chat.py`، `stream.py`، واجهة المحادثة | `dict[str, Any]` يطابق `ReportArtifact` |

### 2) النماذج المشتركة في REST و SSE (`schemas/chat.py` + `events.py` + `types/index.ts`)

- **`OutlierItem`**: `row_label`, `column`, `value`, `score`, `reason`.
- **`AnalysisPayload`**: `summary`, `metrics`, `outliers`, `trend`.
- **`ChartPayload`**: `chart_type` (`bar` | `line` | `pie` | `scatter`), `title`, `x_label`, `y_label`, `labels`, `values`, `series_name`.
- **`ReportArtifact`**: `report_id`, `title`, `filename`, `format` (`docx` افتراضياً | `pdf` | `xlsx` | `csv`), `download_url` — يدعم إخراج التقارير الرسمية المنسقة مسبقاً بترويسة وشعار وتذييل بصيغة Word (`.docx`).
- الحقول `analysis` و `chart` و `report` اختيارية (`None` افتراضياً) في `ChatResponse` و `FinalPayload` لضمان التوافق الخلفي الكامل مع اختبارات Sprint 1 و Sprint 2.

### 3) حدود ملفات العمل المتوازي في Sprint 3

| المسار | الملفات المملوكة للعضو (بلا تعارض) |
|---|---|
| **وكيل التحليل + الأدوار والأمان والتدقيق** | `app/agents/analyst_agent.py`، `app/services/audit/*`، `app/api/v1/endpoints/audit.py`، `app/api/v1/endpoints/users.py`، `app/services/auth/*` |
| **وكيل التقارير + التصدير ومكونات العرض** | `app/agents/reporter_agent.py`، `app/services/reports/*`، `app/api/v1/endpoints/reports.py`، `frontend/src/components/chat/ChartCard.tsx`، `frontend/src/components/chat/ReportExportMenu.tsx` |
| **تنسيق القائد والتهيئة والربط** | `app/agents/supervisor.py`، `app/agents/graph.py`، `app/agents/sql_agent.py`، `app/services/vault/*`، `app/api/v1/endpoints/chat.py`، `app/api/v1/endpoints/stream.py` |

---

## العواقب

- يستطيع كل عضو التفرع من `dev` فور دمج هذه الدفعة والعمل باستقلالية كاملة مع ضمان توافق الأنواع بين الخلفية والواجهة.
- تظل جميع اختبارات CI تعمل بوضع `LLM_PROVIDER=mock` دون اعتماد خارجي، ويؤجل القياس الحي الكامل على `golden_dataset` إلى بوابة التقييم الختامية بعد اكتمال دمج مهام Sprint 3.
