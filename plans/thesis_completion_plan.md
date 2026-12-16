# خطة إكمال مشروع «بيان» المطابقة لوثيقة التخرج (Bayan-Documentation)

**الفرع المستهدف:** `feat/p0-p1-adr009-completion`  
**المرجع الحاكم:** وثيقة التخرج الرسمية في المستودع الشقيق (`../Bayan-Documentation`) — الفصول 3 و4 و5 و6 و7، ومصفوفة تتبع المتطلبات (`FR-01`..`FR-29` و `UC-01`..`UC-07` و `NFR-01`..`NFR-20`).  
**القاعدة الذهبية:** **لا تعقيد خارج نطاق الوثيقة، ولا نقصان يخلّ بمصفوفة التتبع في المناقشة.**

---

## 1. خلاصة المقارنة السريعة بين الوثيقة والكود الحالي

### أ) ما هو مكتمل وممتاز في الكود الحالي (لا يُعاد بناؤه)
1. **البنية التحتية والوكلاء الأساسيون:** بوابة [`backend/app/main.py`](backend/app/main.py)، المشرف [`backend/app/agents/supervisor.py`](backend/app/agents/supervisor.py)، وكيل الاستعلام [`backend/app/agents/sql_agent.py`](backend/app/agents/sql_agent.py) بحارس الشجرة النحوية وحلقة الإصلاح الذاتي (3 محاولات)، وكيل الاسترجاع [`backend/app/agents/rag_agent.py`](backend/app/agents/rag_agent.py) بالعزل والاستشهاد المهيكل، ووكيل المُعِدّ [`backend/app/agents/reporter_agent.py`](backend/app/agents/reporter_agent.py) بما يشمل المسار الهجين (`RAG -> SQL -> Reporter`).
2. **الفهرس الدلالي والكتالوج التلقائي والقيم الفئوية:** الاستبطان الحتمي، عينة القيم الفئوية (`ADR-010`)، فهرس `pgvector` الموحد (`ADR-008`)، وإغلاق النفق عبر `CATALOG_SOURCE=auto` لكل مستأجر (`ADR-009`).
3. **حماية المحادثة والجلسات الخادمية:** جلسات قابلة للإبطال في PostgreSQL، حماية `/chat` و `/chat/stream` بفشل مغلق (`401`)، حد معدل الطلبات (`429`)، وسجل المحادثات الخادمي المعزول بـ `(tenant_id, user_id)`.

### ب) ما كان تضخيماً خارج الوثيقة ويُستبعد رسمياً (تجنب تشتيت النطاق)
استناداً إلى جدول قيود النظام في الفصل الثالث (`sec3_requirements.tex`) والفصل الأول من الوثيقة:
1. **إلغاء مهايئات الأنظمة الخارجية (`Odoo XML-RPC` / `ERPNext REST` / `SAP` / `MySQL` / `SQL Server`):** الوثيقة تنص صراحةً على أن الاتصال المباشر مخصص لـ **PostgreSQL** (مع محاكاة مخطط Odoo الجامعي)، وتدرج الأنظمة الأخرى ضمن التوسع المستقبلي في الفصل السابع. (يُبقى `SQLite` فقط للاختبارات المعزولة السريعة في CI).
2. **إلغاء وضع «جرّب بلا تسجيل» العام المفتوح:** يتعارض مع الشرط المسبق في `UC-01` («أن يكون المستخدم مسجَّل الدخول») ومع مبدأ الفشل المغلق في `ADR-009`.
3. **إلغاء معالج اشتراك الشركات التجاري المفتوح (SaaS Public Signup):** الوثيقة تحدد بوضوح هيكلة ذات مستويين يدير فيها مسؤول المنصة (`PA`) تهيئة المؤسسة (`UC-07`)، ويدير مسؤول تقنية المعلومات بالمؤسسة (`Tenant IT Admin`) مستخدمي مؤسسته (`UC-04`) ومصادرها (`UC-05`).

### ج) الفجوات الفعلية المتبقية لإغلاق التزامات الوثيقة 100%
| المرجع في الوثيقة | الالتزام المسجل في مصفوفة التتبع (الفصل 4) | الوضع الفعلي في الكود اليوم | القرار التنفيذي |
|---|---|---|---|
| **UC-03** + **FR-21..25** | سلسلة `sql_agent -> analyst_agent -> reporter_agent`، استخراج مؤشرات واتجاهات، كشف القيم الشاذة (`Outliers`)، رسوم بيانية، وتصدير التقارير | [`backend/app/agents/analyst_agent.py`](backend/app/agents/analyst_agent.py) هيكل فارغ فقط، وغير موصول بعد `sql_agent` في [`backend/app/agents/graph.py`](backend/app/agents/graph.py)؛ والتصدير يقتصر على CSV محلي | **إكمال إلزامي (الدفعة 1)** |
| **UC-04** + **FR-02, FR-04** | شاشة إدارة المستخدمين والأدوار في لوحة الإدارة (الشكل السلكي `fig:wireframes-admin`) وتخصيص المشاهد/المستويات | الأدوار الأربعة مبرمجة في [`backend/app/services/auth/roles.py`](backend/app/services/auth/roles.py) لكن **بلا نقاط API لإدارة الأعضاء وبلا واجهة** | **إكمال إلزامي (الدفعة 2)** |
| **UC-06** + **FR-05, FR-26** | سجل تدقيق شامل (`Audit Log`) يسجل الاستعلامات والقرارات والرفض الأمني وأثر الوكلاء مع شاشة عرض وتصفية وتصدير CSV | لا يوجد جدول `bay_audit_logs` ولا واجهة تدقيق في لوحة الإدارة | **إكمال إلزامي (الدفعة 2)** |
| **UC-05 & UC-07** + **FR-19, FR-28, FR-29** | ربط قاعدة المؤسسة بحساب قراءة فقط، التهيئة التشاركية (اقتراح النموذج + اعتماد الإنسان) مع التصنيف الرباعي (`Public`, `Masked`, `Restricted`, `Blacklist`)، وفهرسة مستندات PDF/DOCX/TXT | `execute_readonly` مثبت على قاعدة الجامعة العامة فقط؛ كلمات مرور المصادر تُمسح دون خزن مشفر؛ الواجهة تمنع رفع `.pdf` رغم جاهزية الباك إند؛ شاشة التهيئة معقدة بـ 9 تبويبات | **إكمال وتبسيط (الدفعة 3)** |
| **UC-01** + **FR-09, FR-14** | دقة تحويل NL2SQL **≥ 90%** ودعم الأسئلة الحوارية واسترجاع الجلسات السابقة | المشهدان في [`database/university_demo/04_views.sql`](database/university_demo/04_views.sql) غير مطبقين في `make dev-db`؛ أمثلة البرومبت 4 فقط وثابتة؛ `stream.py` لا يحفظ نص SQL؛ النقر على محادثة سابقة لا يفتحها في شاشة المحادثة | **إكمال وصقل (الدفعة 4)** |
| **الفصول 5 و6 و7** | اختبارات الوحدة والتكامل والأداء، نتائج الدقة والأمانة والكمون على Golden Dataset، ولقطات الواجهات النهائية | الفصول 5 و6 و7 في `Bayan-Documentation` قوالب فارغة تنتظر مخرجات القياس الحي وتوثيق التكيفات المعمارية | **بوابة التقييم النهائية (الدفعة 5)** |

---

## 2. المعمارية المستهدفة وتدفق النظام بعد الإكمال

```mermaid
flowchart TD
    subgraph AdminFlow [مرحلة التهيئة والإدارة - UC-04 / UC-05 / UC-06 / UC-07]
        A1[ربط قاعدة PostgreSQL للقراءة فقط بحفظ مشفر AEAD] --> A2[استبطان حتمي للجداول والعلاقات والقيم الفئوية]
        A2 --> A3[اقتراح دلالي من النموذج: مسميات عربية + تصنيف أمني رباعي]
        A3 --> A4[مراجعة واعتماد المشغل البشري + رفع لوائح PDF / DOCX / TXT]
        A4 --> A5[فهرسة موحدة في pgvector وتفعيل Catalog v2 للمؤسسة]
        A5 --> A6[إدارة المستخدمين والأدوار والمشاهد المسموحة + مراقبة سجل التدقيق]
    end

    subgraph ChatFlow [مسار المحادثة والوكلاء الخمسة - UC-01 / UC-02 / UC-03]
        U[سؤال المستخدم العربي في واجهة المحادثة RTL] --> G[فحص الجلسة وحد المعدل وجاهزية المؤسسة]
        G --> SUP[الوكيل المشرف Supervisor]
        SUP -->|استشارة عامة| END1[إجابة مباشرة]
        SUP -->|طلب كتابة أو حذف| REF[رفض أمني صريح مسجل في التدقيق]
        SUP -->|سؤال لوائح| RAG[وكيل الاسترجاع RAG]
        SUP -->|سؤال بيانات| SQL[وكيل قواعد البيانات SQL فوق مشاهد المؤسسة]
        RAG -->|معيار لائحي هجين| SQL
        RAG -->|إجابة موثقة بالمصادر| REP[وكيل المعد Reporter]
        SQL -->|سؤال تحليلي أو اتجاه أو مقارنة| ANA[وكيل المحلل Analyst: إحصاءات + كشف شواذ + رسم بياني]
        SQL -->|سؤال بيانات مباشر| REP
        ANA --> REP
        REP --> OUT[إجابة عربية + جدول منسق + رسم بياني + استشهادات + تصدير + حفظ بالتدقيق]
    end
```

---

## 3. خطة التنفيذ المقسمة إلى 5 دفعات مركّزة

### القواعد الصارمة الحاكمة لجميع الدفعات
1. جميع الاختبارات تعمل وتنجح بوضع `LLM_PROVIDER=mock` دون أي اتصال خارجي في CI.
2. فحص الجودة `ruff check app tests` وفحص أنواع الواجهة `tsc --noEmit` واختبارات `vitest run` نظيفة في كل دفعة.
3. التزام (Commit) مستقل لكل دفعة بعنوان عربي واضح يربط الدفعة بمتطلبات الوثيقة.
4. عدم المساس بحواجز الأمان: الفشل المغلق (`401`)، عزل المستأجرين، حارس AST، وتعافي الـ 3 محاولات.
5. لا يُستخدم النموذج اللغوي الحي إلا في **الدفعة 5 (البوابة النهائية للقياس)**.

---

### الدفعة 1: تفعيل وكيل المحلل والسلسلة التحليلية والرسوم والتصدير (`UC-03` + `FR-21..25`)

* **الهدف:** إحياء الوكيل الخامس الوحيد المتبقي كعلبة فارغة (`analyst_agent`) وربط مسار `sql_agent -> analyst_agent -> reporter_agent` كما صُمم في الفصل الرابع (`sec2_agents.tex`).
* **ما سيُنفذ بدقة:**
  1. **بناء [`backend/app/agents/analyst_agent.py`](backend/app/agents/analyst_agent.py):**
     - حساب المؤشرات الإحصائية الحتمية على `query_results` (المجموع، المتوسط، الوسيط، الأعلى، الأدنى، نسب التوزيع) دون اختراع أرقام.
     - كشف القيم الشاذة (`Outliers`) إحصائياً عبر معيار المدى الربيعي (`IQR`) عند توفر صفوف رقمية كافية، وإدراج تنبيه عربي صريح عند اكتشافها وفاءً بـ `FR-22` والتدفق البديل لـ `UC-03`.
     - اختيار مواصفة الرسم البياني تلقائياً وفق قواعد الوثيقة (`line` للسلاسل الزمنية/الدفعات، `bar` للمقارنات الفئوية، `pie` للنسب المكونة لكل) بعناوين عربية من الكتالوج.
     - دعم إثراء القراءة التحليلية عبر `get_llm("analyst")` في الوضع الحي مع ارتداد حتمي كامل في وضع `mock`.
  2. **ربط الحواف في [`backend/app/agents/graph.py`](backend/app/agents/graph.py) و [`backend/app/agents/supervisor.py`](backend/app/agents/supervisor.py):**
     - عند اكتشاف نية تحليلية/تقريرية («حلل»، «قارن»، «اتجاه»، «تطور»، «تقرير»، «شاذة»، «نسبة»)، يبني المشرف خطة `["sql_agent", "analyst_agent", "reporter_agent"]` (أو الهجين الرباعي عند اقترانها بلائحة).
  3. **العقد والواجهة الأمامية (الرسم البياني + تصدير التقرير `FR-24`, `FR-25`):**
     - إضافة حقل اختياري متوافق خلفياً `chart: ChartPayload | None = None` في [`backend/app/schemas/chat.py`](backend/app/schemas/chat.py) و [`backend/app/core/events.py`](backend/app/core/events.py).
     - بناء مكون رسم بياني عربي خفيف بـ SVG متوافق مع RTL (`frontend/src/components/chat/ChartCard.tsx`) دون إثقال الحزمة بمكتبات خارجية ضخمة.
     - ترقية تصدير النتائج والتقرير في [`frontend/src/components/chat/AssistantMessage.tsx`](frontend/src/components/chat/AssistantMessage.tsx) و [`frontend/src/components/chat/ResultsTable.tsx`](frontend/src/components/chat/ResultsTable.tsx) لدعم تنزيل **CSV**، **Excel (`.xls` / SpreadsheetML متوافق مع العربية UTF-8)**، وطباعة/حفظ **PDF** منسق للتقرير التحليلي.
* **الملفات المستهدفة:**
  - `backend/app/agents/analyst_agent.py`، `backend/app/agents/graph.py`، `backend/app/agents/supervisor.py`، `backend/app/agents/reporter_agent.py`
  - `backend/app/agents/state.py`، `backend/app/schemas/chat.py`، `backend/app/core/events.py`
  - `frontend/src/types/index.ts`، `frontend/src/components/chat/ChartCard.tsx`، `frontend/src/components/chat/AssistantMessage.tsx`، `frontend/src/lib/chat/export-report.ts`
  - `backend/tests/test_analyst_agent_and_uc03.py`، `frontend/src/components/chat/__tests__/chart-and-export.test.tsx`
* **معيار القبول:**
  - سؤال تحليلي في وضع `mock` يمر عبر `supervisor -> sql_agent -> analyst_agent -> reporter_agent`، ويكتشف قيمة شاذة مزروعة في بيانات الاختبار، ويعيد `chart` صالحاً، وتنجح اختبارات التصدير بصيغه الثلاث دون كسر أي اختبار عقد قائم.

---

### الدفعة 2: لوحة الإدارة المؤسسية — سجل التدقيق الشامل وإدارة المستخدمين والأدوار (`UC-04` + `UC-06` + `FR-02, FR-04, FR-05, FR-26`)

* **الهدف:** تجسيد المخطط السلكي للوحة الإدارة في الفصل الرابع (`sec7_ui.tex` — الشكل `fig:wireframes-admin`) بمهمتي الحوكمة الأساسيتين: إدارة المستخدمين والأدوار، وسجل التدقيق ومسار التنفيذ.
* **ما سيُنفذ بدقة:**
  1. **وحدة سجل التدقيق الشامل (`backend/app/services/audit/`):**
     - جدول `bay_audit_logs` في قاعدة المنصة يطابق الحقول القانونية في `ADR-004` والفصل الرابع: `audit_id`، `created_at`، `tenant_id`، `user_id`، `actor_role`، `conversation_id`، `action` (`chat_query` / `security_refusal` / `login` / `user_role_change` / `source_connect` / `report_export`)، `route`، `sql_query`، `rows_count`، `status_decision`، `duration_ms`، و `agent_trace` (JSONB).
     - تسجيل تلقائي لكل محادثة (عبر `/chat` و `/chat/stream`) بما فيها حالات الرفض الأمني وحجب الحارس النحوي، مع إصلاح حفظ `sql_query` في [`backend/app/api/v1/endpoints/stream.py`](backend/app/api/v1/endpoints/stream.py) وتصحيح `retry_after` في [`backend/app/services/ratelimit.py`](backend/app/services/ratelimit.py).
     - نقاط نهاية `GET /api/v1/audit` (مع فلترة بالمستخدم، النوع، الحالة، والتاريخ ضمن `tenant_id` حصراً) و `GET /api/v1/audit/export.csv` لتصدير السجل المفلتر كملف CSV (`UC-06`).
  2. **إدارة المستخدمين والأدوار والمشاهد المسموحة (`UC-04`):**
     - توحيد تفويض الأدوار المؤسسية الأربعة في [`backend/app/services/auth/roles.py`](backend/app/services/auth/roles.py) مع [`backend/app/api/v1/endpoints/documents.py`](backend/app/api/v1/endpoints/documents.py) ومسارات الإدارة.
     - نقاط نهاية `GET / POST / PATCH /api/v1/users` لإضافة مستخدم جديد داخل المؤسسة، تعيين دوره (`admin` / `analyst` / `viewer`)، تحديد مشاهده المسموحة (`allowed_views`)، أو تعطيل حسابه — مع **منع تعطيل المسؤول النشط الوحيد** حرفياً كما يشترط التدفق البديل لـ `UC-04`.
  3. **واجهة لوحة الإدارة (`frontend/src/app/admin/` أو توسيع `/platform` و `/settings`):**
     - شاشة عربية منظمة تعرض تبويبي **«المستخدمون والأدوار»** و **«سجل التدقيق ومسار التنفيذ»** (مع درج عرض تفاصيل `agent_trace` و `sql_query` وزر تصدير CSV).
* **الملفات المستهدفة:**
  - `backend/app/services/audit/repository.py`، `backend/app/services/audit/service.py`، `backend/app/api/v1/endpoints/audit.py`
  - `backend/app/api/v1/endpoints/users.py`، `backend/app/services/auth/repository.py`، `backend/app/services/auth/service.py`
  - `backend/app/api/v1/endpoints/chat.py`، `backend/app/api/v1/endpoints/stream.py`، `backend/app/api/v1/endpoints/documents.py`، `backend/app/services/ratelimit.py`
  - `frontend/src/app/admin/page.tsx`، `frontend/src/components/admin/UsersRolesTab.tsx`، `frontend/src/components/admin/AuditLogsTab.tsx`، `frontend/src/components/Sidebar.tsx`
  - `backend/tests/test_audit_log_uc06.py`، `backend/tests/test_users_roles_uc04.py`
* **معيار القبول:**
  - كل سؤال ناجح أو مرفوض أمنياً يظهر في `bay_audit_logs` مع أثر الوكلاء وقابل للتصدير بصيغة CSV؛ اختبار منع تعطيل آخر مسؤول نشط ينجح؛ واختبارات العزل السالبة تثبت عدم قدرة موظف عادي على قراءة التدقيق أو تعديل الأدوار (`403`) وعدم تسرب سجلات بين مستأجرين.

---

### الدفعة 3: التهيئة التشاركية المبسطة وخزن اعتماد القاعدة ورفع PDF (`UC-05` + `UC-07` + `FR-19, FR-28, FR-29`)

* **الهدف:** جعل التهيئة تعمل كما أردت تماماً وكما تصفها الوثيقة: المهيّئ يربط قاعدة PostgreSQL الخاصة بالمؤسسة بأمان، يستكشف النظام جداولها وعلاقاتها وقيمها الفئوية، يساعده النموذج باقتراح المسميات العربية والتصنيف الأمني الرباعي، يراجعها المهيّئ ويعتمدها، ويرفع مستندات المؤسسة شاملةً **PDF**، ثم يعمل وكيل SQL و RAG على بيانات المؤسسة فوراً.
* **ما سيُنفذ بدقة:**
  1. **خزن اعتماد مشفر خفيف وربط التنفيذ بقاعدة المؤسسة:**
     - بناء مخزن أسرار مشفر (`AEAD` بمفتاح بيئة `BAYAN_SECRET_KEY` واشتقاق قياسي مقترن بهوية `tenant_id:source_id`) في قاعدة المنصة يحفظ بيانات اتصال القراءة فقط لقاعدة PostgreSQL الخاصة بالمؤسسة دون كشفها في لقطات التهيئة أو السجلات.
     - تحديث [`execute_readonly()`](backend/app/agents/sql_agent.py:199) ليقرأ اتصال المصدر المفعّل للمستأجر السائل (`tenant_id`)، مع الارتداد السلس إلى `odoo_database_url` للمستأجر التجريبي `university-demo` (ودعم `SQLite` للقراءة فقط في اختبارات التكامل السريعة).
  2. **إنفاذ المستويات الأمنية الأربعة (`Public`, `Masked`, `Restricted`, `Blacklist`) عملياً (`FR-29`):**
     - استبعاد الكائنات المصنفة `Blacklist` كلياً من الفهرسة والكتالوج (منفذ جزئياً ويُحكم اختباره)، وتقنيع الحقول الحساسة الموسومة في المشاهد المقنّعة (`Masked` مثل إخفاء أرقام الهاتف والبريد لغير المخولين)، وحصر المشاهد `Restricted` بالأدوار المخولة أو الممنوحة في `allowed_views`.
  3. **تفعيل رفع ملفات PDF في الواجهة وشاشة التهيئة المبسطة:**
     - تحديث [`frontend/src/lib/documents-api.ts`](frontend/src/lib/documents-api.ts) و [`frontend/src/components/settings/DocumentsSettingsTab.tsx`](frontend/src/components/settings/DocumentsSettingsTab.tsx) لقبول `.pdf` (`application/pdf`) المتاح أصلاً في [`backend/app/services/ingestion/extractors.py`](backend/app/services/ingestion/extractors.py).
     - توفير واجهة تهيئة تشاركية مبسطة وموجهة في `/platform/onboarding` تختزل التعقيد البصري في **4 خطوات متسلسلة واضحة** فوق نفس المحرك الخلفي المتين: **(1) اتصال القاعدة (أو زر تجربة قاعدة الجامعة) ← (2) الاكتشاف ومراجعة مسميات النموذج وتصنيف الأمان ← (3) رفع وفهرسة اللوائح (PDF/DOCX/TXT) ← (4) التفعيل وأسئلة الجاهزية**، مع حراسة إرشادية لطيفة في شاشة المحادثة إذا دخل المستخدم لمؤسسة لم تُفعَّل بعد.
* **الملفات المستهدفة:**
  - `backend/app/services/vault/crypto.py`، `backend/app/services/vault/repository.py`
  - `backend/app/agents/sql_agent.py`، `backend/app/api/v1/endpoints/onboarding.py`، `backend/app/core/config.py`
  - `frontend/src/lib/documents-api.ts`، `frontend/src/components/settings/DocumentsSettingsTab.tsx`، `frontend/src/components/onboarding/GuidedOnboardingWizard.tsx`، `frontend/src/app/platform/onboarding/page.tsx`
  - `backend/tests/test_tenant_db_vault_and_masking.py`، `backend/tests/test_ingestion/test_pdf_api_upload.py`
* **معيار القبول:**
  - ربط مصدر بيانات لمؤسسة مستقلة، تشغيل الاكتشاف التشاركي واعتماده، رفع ملف PDF نصي عربي، ثم طرح سؤال بيانات وسؤال لائحة من حساب موظف تلك المؤسسة والحصول على إجابتين معزولتين تماماً عن قاعدة الجامعة.

---

### الدفعة 4: رفع دقة استعلامات SQL نحو ≥ 90% وصقل الحوار التابع (`UC-01` + `FR-07, FR-09, FR-14`)

* **الهدف:** معالجة كل مسببات الإخفاق المتبقية في توليد SQL قبل القياس الحي النهائي، وإكمال سلاسة تجربة المحادثة اليومية.
* **ما سيُنفذ بدقة:**
  1. **تفعيل المشاهد الخمسة الكاملة لقاعدة الجامعة:**
     - ربط تطبيق [`database/university_demo/04_views.sql`](database/university_demo/04_views.sql) تلقائياً ضمن هدف `make dev-db` في [`Makefile`](Makefile) و [`database/university_demo/verify.sh`](database/university_demo/verify.sh)، وتحديث الكتالوج الثابت/الدلالي ليغطي أسئلة الربط المالي والديموغرافي المعقدة.
  2. **مكتبة أمثلة استعلامات معيارية نظيفة (Few-Shot بدون أي تسرب):**
     - توسيع أمثلة البرومبت في [`backend/app/llm/prompts/sql_generation.py`](backend/app/llm/prompts/sql_generation.py) بمكتبة أمثلة مختارة حسب فئة السؤال (تجميع، فلترة عربية، ربط، مقارنة `LIMIT 1`، نسب مئوية، وسلاسل دفعات) مكتوبة بصياغات مستقلة كلياً عن [`evaluation/golden_dataset/questions.json`](evaluation/golden_dataset/questions.json) مع اختبار آلي يمنع أي تطابق نصي مع أسئلة التقييم.
  3. **فهم الأسئلة الحوارية التابعة واسترجاع المحادثات السابقة في الواجهة:**
     - تمرير ملخص آخر دورين من `history` إلى [`build_sql_messages()`](backend/app/llm/prompts/sql_generation.py:82) ليفهم وكيل SQL الأسئلة التابعة («وماذا عن الطالبات فقط؟»، «رتبهم تنازلياً»).
     - تحديث [`frontend/src/components/Sidebar.tsx`](frontend/src/components/Sidebar.tsx) و [`frontend/src/components/chat/ChatInterface.tsx`](frontend/src/components/chat/ChatInterface.tsx) بحيث يفتح النقر على أي محادثة سابقة من السجل الخادمي رسائلها مباشرة داخل `/chat?c={id}` لاستكمال الحوار عليها، إضافةً إلى إتاحة إرسال ملاحظة تصحيح من المستخدم تحفظ للمراجعة في تحسين توجيهات المؤسسة.
* **الملفات المستهدفة:**
  - `Makefile`، `database/university_demo/verify.sh`، `backend/app/agents/sql_catalog.py`
  - `backend/app/llm/prompts/sql_examples.py`، `backend/app/llm/prompts/sql_generation.py`، `backend/app/agents/sql_agent.py`
  - `frontend/src/components/Sidebar.tsx`، `frontend/src/components/chat/ChatInterface.tsx`
  - `backend/tests/test_sql_fewshot_and_followup.py`
* **معيار القبول:**
  - نجاح اختبار انعدام التسرب بين أمثلة البرومبت و `questions.json` بنسبة 100%، ونجاح استكمال محادثة متعددة الأدوار واسترجاعها من الخادم إلى شاشة المحادثة مباشرة.

---

### الدفعة 5: توثيق التكيفات المعمارية (`ADR-011`) وبوابة القياس الحي لفصول التخرج (الفصول 5 و6 و7)

* **الهدف:** إغلاق الفجوة التوثيقية والقياسية بين المستودع البرمجي ومستودع الوثيقة (`Bayan-Documentation`) وتوليد جميع الجداول والأرقام الرسمية الجاهزة للنقل إلى الفصول 5 و6 و7.
* **ما سيُنفذ بدقة:**
  1. **إصدار [`docs/adr/ADR-011-thesis-alignment-and-analyst-audit-completion.md`](docs/adr/ADR-011-thesis-alignment-and-analyst-audit-completion.md):**
     - يوثق بوضوح أكاديمي رصين التكيفات الهندسية المعتمدة بين الفصل الرابع والتنفيذ الفعلي (توحيد Qdrant داخل `pgvector` وفق `ADR-008`، اعتماد `PBKDF2-HMAC-SHA256` والجلسات الخادمية القابلة للإبطال بدلاً من JWT عديم الحالة وفق `ADR-007`، وتوحيد نماذج التضمين بـ 1024 بُعداً) بحيث تُذكر في الفصل الخامس باعتبارها تحسينات هندسية موثقة لا تعارضات.
  2. **تثبيت وتوسيع مجموعة التقييم الذهبية (`evaluation/golden_dataset/questions.json`):**
     - تثبيت جميع الأسئلة ذات الحالة `seed` إلى `verified` بعد تشغيل `verify_dataset.py` على قاعدة الجامعة المحدثة، وإكمال المجموعة لتغطي كافة الفئات العشر (بما فيها الفصحى والعامية اليمنية المبسطة وأسئلة التحليل `UC-03`).
  3. **التشغيل الرسمي للعدّادات الأربعة على النموذج الحي:**
     - `evaluation/runners/run_safety.py` (هدف: صفر تسريب أمني 100%).
     - `evaluation/runners/run_sql_accuracy.py` (مقارنة قبل/بعد العروض الذكية والقيم الفئوية لإثبات فرضية البحث `RQ1` والوصول لعتبة الدقة المستهدفة).
     - `evaluation/runners/run_rag_faithfulness.py` (قياس أمانة الاسترجاع وانعدام الهلوسة لإثبات `RQ2`).
     - `evaluation/runners/run_latency.py` (قياس `p50` و `p95` مقابل المتطلب `NFR-01` لإثبات `RQ4`).
  4. **توليد تقرير النتائج النهائي الشامل (`docs/evaluation/THESIS_CHAPTERS_5_6_7_EVIDENCE_AR.md`):**
     - يحتوي على الجداول الرقمية جاهزة الصياغة للفصل الخامس (إحصائيات اختبارات الوحدة والتكامل والأمان) والفصل السادس (النتائج الكمية والنوعية ومناقشة الأسئلة البحثية `RQ1`–`RQ5`) والفصل السابع (ملخص تحقيق الأهداف والقيود والأعمال المستقبلية).

---

## 4. تسلسل الاختبارات الإلزامي عقب كل دفعة

1. تشغيل اختبارات الدفعة الجديدة بحالاتها الموجبة والسالبة (`LLM_PROVIDER=mock`).
2. تشغيل اختبارات العقود المجمدة:
   - `pytest tests/test_catalog_contract.py tests/test_sql_agent.py tests/test_chat_protection.py tests/test_sprint2_e2e.py`
   - `python evaluation/runners/run_safety.py`
3. تشغيل حزمة الخلفية كاملة وفحص الأسلوب: `pytest tests -q` و `ruff check app tests`.
4. تشغيل حزمة الواجهة وفحص الأنواع: `npm test` (`vitest run`) و `npm run lint` (`tsc --noEmit`).
