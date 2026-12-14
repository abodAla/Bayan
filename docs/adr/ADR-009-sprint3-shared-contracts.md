# ADR-009 (مقترح): العقود المشتركة لمنظومة الوكلاء في Sprint 3

**الحالة:** مقترح للمراجعة — غير معتمد أو منفذ بعد  
**التاريخ:** 2026-12-14  
**المهمة:** AK-01 — عبدالكريم، بالتنسيق مع وليد ومحمد نجيب وقائد المشروع  
**المستودع:** `abodAla/Bayan`  
**خط الأساس المراجع:** `dev` @ `15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f`؛ مطابق لفرع `dev` في مستودع الفريق وقت المراجعة.  
**القرار المطلوب:** اعتماد العقود أدناه عبر PR وفق ADR-004 وCODEOWNERS قبل تعديل الملفات المشتركة. هذه الوثيقة لا تدّعي اكتمال التنفيذ أو نجاح الاختبارات.

## 1. السياق والمبادئ

بيان مساعد مؤسسي عام؛ الجامعة بيئة اختبار وليست افتراضاً ثابتاً في النواة. تكتمل منظومة الوكلاء الخمسة في Sprint 3، ويعاد استخدام التهيئة الذكية والفهرسة الدلالية والمصادقة وعقود SSE الموجودة. لا وكيل سادس للأمان ولا نظام تخزين موازٍ. يستخدم النظام PostgreSQL وpgvector وفق ADR-008؛ الإشارات القديمة إلى Qdrant في ADR-004 وADR-007 تاريخية.

- **عقد واحد، مستهلكان:** تستخدم REST وSSE نماذج مخرجات مشتركة، مع أنواع TypeScript متطابقة. الواجهة لا تحسب أرقام التقرير من نص النموذج.
- **التوافق الخلفي:** الحفاظ على الحقول الحالية وتوقيعات العقد `(state) -> dict`. تضاف الحقول الجديدة اختيارياً إلى العقد العام. أي تغيير سلوكي متعمد يراجع صراحة.
- **الأمان:** الهوية والتفويض من الخادم حصراً. البحث الدلالي يختار الموارد المسموحة ولا يمنح الصلاحيات. رفض افتراضي عند غياب الهوية أو النطاق أو تعطل التفويض.
- **الدقة:** SQL ومحركات الحساب والتصدير تنتج الأرقام؛ النموذج يفسر حقائق متحققة، لا يخترع بيانات أو مصادر.
- **mock-first:** اختبار المنطق أولاً دون اتصال بالنماذج الخارجية، ثم اختبار PostgreSQL/pgvector وبيئة نموذج حقيقي. لا يتجاوز وضع mock التفويض في مسار مؤسسي.
- **ملكية العقود:** لا تعدل الملفات المجمدة أو اختبارات العقد إلا بمراجعة قائد المشروع (ADR-004، CODEOWNERS). 

## 2. مراجعة خط الأساس وملاحظات التنفيذ

| المكون | الوضع عند الالتزام المراجع | العمل |
|---|---|---|
| `agents/state.py` | TypedDict مع reducers للقوائم | توسيع الحالة دون تكرار الحقول |
| `agents/supervisor.py` | توجيه حتمي/مهيكل وهجين؛ التحليل والتقرير قد يوجهان مباشرة | خطة ذات تبعيات وتهيئة الاستيضاح |
| `agents/graph.py` | SQL لا ينتقل إلى Analyst؛ Analyst ينتهي مباشرة | حواف مشروطة بنتائج وصلاحيات |
| `agents/analyst_agent.py` | هيكل Sprint 3 | محرك حسابي + تفسير + رسوم |
| `agents/reporter_agent.py` | صياغة حتمية ولغوية جزئية | تقارير منظمة وتصدير؛ تصحيح دور المصنع |
| `agents/sql_catalog.py` | عقد ثابت `get_catalog(allowed_views=None)`؛ سياق إعداد عام وارتداد v1 | مسار scoped جديد متوافق مع العقد القديم في الاختبار |
| `agents/sql_agent.py` | SQLGlot وإصلاح حتى ثلاث محاولات؛ اتصال Odoo من الإعدادات | نطاق المصدر والمشاهد المؤهلة وحارس آمن |
| `agents/rag_agent.py` | استرجاع tenant + تصنيف عام | تحديد المستندات المسموحة قبل البحث |
| `api/v1/endpoints/chat.py` و`stream.py` | fallback إلى tenant افتراضي؛ بناء استجابات منفصل | مدخل موحد وبناء مخرجات واحد |
| `schemas/chat.py` و`core/events.py` | TablePayload وCitationItem وأثر التنفيذ | إضافة التحليل والتقرير وحالة النتيجة |
| `frontend/src/types/index.ts` | أنواع TS للمخرجات الحالية | تحديث مطابق لـPydantic |
| `frontend/src/lib/chat/chat-session.ts` و`chat-history.ts` | تخزين محلي؛ history نصي من العميل | سياق خادمي ومراجع نتائج آمنة |
| `services/agent_instructions/registry.py` | أربعة وكلاء | تسجيل analyst وربط المشرف في تخطيط المسار |
| `llm/provider.py` | خمسة أدوار مصنع مستقلة عن أسماء العقد | إعادة الاستخدام؛ لا SDK مباشر |

**نتائج مراجعة المصدر (لم تختبر أثناء التشغيل):**
1. `reporter_agent.py`: يستدعي `get_llm(REPORTER_AGENT_NAME)` حيث القيمة `reporter_agent`، بينما المصنع يقبل `reporter`. الاستثناء يمسكه مسار الارتداد الحتمي، ما يحجب مشكلة الصياغة اللغوية في الوضع الحقيقي. الإصلاح ضمن مهمة Reporter مع اختبار non-mock وهمي.
2. `supervisor.py`: التوجيهات الديناميكية مستهلكة في مسار الإجابة المباشرة؛ دالة التخطيط تحتاج استهلاكاً صريحاً مع تحقق برمجي من الخطة.
3. `graph.py`: التحليل المباشر قد لا يملك نتائج؛ لا حافة من SQL إلى Analyst. يُحفظ مسار Sprint 2 الهجين الناجح ويُوسّع.
4. `chat.py`: `_resolve_tenant_id` يمكن أن يرجع tenant من الإعدادات دون Principal. لا يُسمح بذلك في المسار المؤسسي. `stream.py` يمرر `str(exc)` ويجمع النتائج باستخدام `or`؛ يجب التمييز بين تحديث فارغ وعدم تحديث وعدم تسريب أخطاء داخلية.
5. `sql_agent.py`: الحارس يقارن اسم المشهد الحالي دون التأهيل الكامل للمخطط، والاتصال من DSN ثابت. لا يكفي فلتر أسماء المشاهد لإثبات التفويض متعدد المصادر.
6. `indexing/repository.py`: `allowed_views` يقيد إدخالات النوع `view` فقط، لا الأعمدة/الجداول/العلاقات. عند البحث عن المشاهد يلزم `entry_types=["view"]` بالإضافة إلى نطاق المصدر والموارد. أي بحث عن أنواع أخرى يحتاج قيد معرفات الموارد أو ربطاً مؤكداً بمورد مأذون.
7. `TenantScope` يضبط tenant ومستويات المستندات، ولا يضم حالياً معرفات الوثائق. يلزم توسيعه بالتنسيق مع وليد.
8. `TablePayload.truncated` يجمع اقتطاع التنفيذ والعرض؛ حد العرض 50. لا يستنتج المحلل اكتمال بيانات المؤسسة من الجدول المعروض.
9. `history` المرسل من العميل غير موثوق لإثبات الأرقام أو الصلاحيات. لا يجوز استرجاع نتيجة قديمة بمجرد معرفة معرف المحادثة.

## 3. عقد الهوية والتفويض (داخلي، غير قابل للإرسال للواجهة)

إعادة استخدام `Principal` الموجود في `services/onboarding/governance/identity.py` دون إنشاء هوية موازية: `user_id`, `tenant_id`, `membership_id`, `session_id`, `roles`, `permissions`. يتولى وليد تطوير خدمة التفويض المركزية وربط الجلسة بعضوية المؤسسة النشطة.

الأدوار البشرية: `platform_admin`, `tenant_it_admin`, `employee`. هذه أسماء مقترحة للاعتماد، وتُراجع هجرة `onboarding_operator` بحيث لا يكتسب مستخدم صلاحيات جديدة تلقائياً. مهندس الأوامر صلاحيات محدودة على مستوى المنصة، لا دور بشري رابع. مدير المنصة ليس مخولاً تلقائياً لقراءة بيانات أعمال كل المؤسسات.

### 3.1 شكل العقد الداخلي المقترح

```python
@dataclass(frozen=True)
class ViewGrant:
    entry_id: str          # stable semantic entry ID
    source_id: str
    schema_name: str
    view_name: str
    classification: str  # public | masked | restricted; never blacklist

@dataclass(frozen=True)
class AuthorizationContext:
    principal: Principal
    views: tuple[ViewGrant, ...]
    document_ids: frozenset[str]
    document_security_levels: frozenset[str]
```

- `principal.tenant_id` هو مصدر الحقيقة الوحيد للـtenant. كل ViewGrant ينتمي إلى نفس المؤسسة ومصدر نشط ومصرح به؛ يُتحقق من ذلك في خدمة وليد. أسماء schema/view مأخوذة من السجل الموثوق، لا من النص المولد.
- `views=()` أو `document_ids=frozenset()` تعني منع كل موارد النوع، وليس السماح الكلي. لا `None` بمعنى كل الموارد في مسار المؤسسة.
- تعتمد المنح على `entry_id` الموجود (tenant/source/type/object_ref). لا منح تلقائية للموارد الجديدة، ولا `blacklist` إطلاقاً. `masked` يتطلب مشهداً يخفي فعلياً القيم الحساسة قبل القراءة. `restricted` يحتاج منحة صريحة. مستويات المستندات (عام/داخلي) منفصلة عن تصنيفات البيانات المنظمة.
- لا يحتفظ العقد ببيانات اعتماد الاتصال. يحل الخادم `source_id` إلى اتصال آمن للقراءة فقط من خدمة المصادر.
- صلاحيات وظيفية مقترحة مشتركة: `chat.use`, `sql.query`, `rag.search`, `analytics.use`, `reports.generate`, `reports.export`, `documents.read`, `documents.upload`, `documents.delete`, `users.manage`, `permissions.manage`, `data_sources.manage`, `agent_instructions.read`, `agent_instructions.manage`, `agent_instructions.test`. تُراجع الأسماء النهائية مع وليد وتُعرّف في مكان واحد.
- يتولى الخادم بناء النطاق بعد التحقق من الجلسة، ولا يقبله من جسم الطلب أو ترويسة tenant أو النموذج. يمرر للنظام كقيمة request-scoped لا ترسل إلى LLM ولا تحفظ في سجل محادثة أو checkpoint. إن مرّ عبر AgentState أثناء التنفيذ، فلا يسلسل مع المخرجات العامة ولا يحفظ.
- إعادة التحقق من العضوية والصلاحية عند كل طلب وعند استخدام نتيجة سابقة أو تصديرها. قبل عملية حساسة أو تسليم نتائج طلب طويل يعاد التحقق من التفويض على الموارد المستخدمة؛ عند سحب المنحة يرفض التسليم. لا يستطيع إبطال التفويض استرجاع بيانات سبق تنزيلها على جهاز المستخدم.
- 401 عند غياب الهوية، 403 عند رفض العملية؛ لا يكشف الخطأ وجود مورد غير مأذون. بعد بدء SSE لا يمكن تغيير كود HTTP: يرسل حدث error منقح أو final بحالة refused، بحسب المرحلة، دون بيانات ممنوعة.

### 3.2 حدود التكامل مع SQL وRAG

1. وليد يحل الهوية والمنح ويرجع `AuthorizationContext`؛ عبدالكريم يستهلك العقد ولا يكرر محرك الصلاحيات.
2. SQL يختار مصدراً واحداً مخولاً في الطلب الأولي (الاستعلامات عبر مصادر متعددة خارج هذا الإصدار). عند الغموض يطلب تحديد المصدر؛ لا يستخدم مصدراً افتراضياً غير مفوض.
3. البحث الدلالي يرتب الموارد ضمن النطاق: tenant + source + allowed resource IDs + classification + type. إذا كانت الواجهة الحالية تدعم أسماء المشاهد فقط، يجب ربطها بمعرفات ومخطط ومصدر موثوق، أو توسيع repository. لا تمرر أوصاف موارد غير مصرح بها للنموذج.
4. بناء `SemanticCatalogV2Provider` لكل طلب باستخدام `CatalogBuildOptions` محدد؛ الحارس النهائي يتحقق من الاسم المؤهل بالكامل وCTE وفق نطاقه الحقيقي، والاتصال يمتلك صلاحيات قراءة على المشاهد المطلوبة فقط. لا ارتداد static عند تعطل الكتالوج في المسار المؤسسي. يحافظ اختبار demo على العقد القديم في وضع معزول.
5. RAG يضيف شرط `document_id` المسموح وtenant ومستوى المستند والجيل المرجعي النشط قبل ترتيب top-k. لا ترسل مقاطع مرفوضة للنموذج، ولا تعرض عناوينها أو معرفاتها. قائمة فارغة تعني لا استرجاع.
6. النموذج لا يقرر التفويض. توجيهات محمد نجيب لا تستطيع تغييره. البيانات لا ترسل لمزود سحابي إلا بعد تحقق سياسة المعالجة المسموحة؛ التفويض للقراءة المحلية ليس تصريحاً مستقلاً للنقل الخارجي.

## 4. عقد خطة التنفيذ والمخطط

نحتفظ بـ`route` و`route_plan` كحقلين حاليين: `route` اسم أول عقدة تخصصية/المسار المباشر، و`route_plan` تسلسل معتمد لأسماء العقد (بدون تكرار غير ضروري)، لا سلسلة أوامر مفتوحة من النموذج. المشرف يصنف النية ويقترح احتياجات البيانات/المعرفة/التحليل/التقرير، ثم دالة حتمية تحقق الخطة وتبنيها من قائمة محددة.

| نية | خطة نموذجية (بعد supervisor) |
|---|---|
| general | إجابة مباشرة (`route=supervisor`) |
| query | SQL ثم Reporter وفق السلوك الحالي |
| knowledge | RAG ثم Reporter وفق السلوك الحالي |
| analysis | SQL ثم Analyst ثم Reporter عند الحاجة |
| policy_query | RAG ثم SQL ثم Reporter |
| policy_analysis | RAG ثم SQL ثم Analyst ثم Reporter |
| report | SQL أو RAG أو كلاهما، Analyst إذا لزم، ثم Reporter |
| followup | نتائج سابقة موثقة ومصرح بها أو جلب جديد ثم معالجة |
| clarification | لا أداة قبل الاستيضاح |
| refusal | رفض/إنهاء |

لا يُستدعى SQL بناء على مجرد وجود citation في المسار الهجين: يجب أن تكون الشروط اللازمة كاملة وموثقة ومطابقة لحقول مسموحة. مبدئياً يبقى `policy_context: str` للتوافق؛ تضاف `policy_evidence` المنظمة تدريجياً (conditions, source citation refs, completeness) عند تنفيذ الهجين، ولا تنفذ شروط ناقصة أو ملتبسة. الشروط بيانات تتحقق منها البرمجيات، وليست أوامر موثوقة.

- الحفاظ على اسم كل عقدة وتوقيعها، وعدم إنشاء وكيل إضافي. مسار الاستيضاح يمكن تمثيله بـ`route=supervisor`, `result_status=clarification` دون حدث جديد.
- Analyst لا يبدأ بلا نتائج صالحة/سياق موثوق. Reporter لا يولد أرقاماً غائبة. فشل RAG في مسار يعتمد على سياسة يوقف SQL؛ عدم وجود صفوف صالح يختلف عن الفشل.
- حد خطوات موحد لـ REST وSSE؛ إبقاء الحد الحالي 10 كبداية. حد SQL ثلاث محاولات إجمالاً. لا إعادة توجيه لا نهائية.
- لا يحل الوكيل مكان خدمة التفويض في تقرير الأدوار أو الصلاحيات.
- الحفاظ على مسارات Sprint 2 الافتراضية حتى اعتماد تغييرها (توجد اختبارات تثبت SQL→Reporter وRAG→SQL→Reporter). تحسين تجاوز Reporter للطلبات البسيطة قرار سلوكي مستقل بعد قياسه.

## 5. عقد AgentState (داخلي)

`backend/app/agents/state.py` هو مصدر الحقيقة. تظل الحقول الحالية: `question`, `conversation_id`, `history`, `tenant_id`, `route`, `route_plan`, `sql_query`, `query_results`, `rows_truncated`, `rag_context`, `citations`, `policy_context`, `answer`, `agent_trace`, `error`. تضاف الحقول المقترحة بالتدريج:

| الحقل | النوع / الدلالة | الكاتب |
|---|---|---|
| `authorization_context` | سياق موثوق لكل طلب؛ لا يحفظ ولا يسلسل | API + خدمة وليد |
| `request_id` | معرف خادمي للطلب الواحد | API |
| `intent` | general/query/knowledge/analysis/report/followup وغيرها وفق التصنيف المعتمد | Supervisor |
| `output_format` | chat/pdf/xlsx/csv؛ النية فقط وليست تفويض تصدير | Supervisor |
| `data_metadata` | DatasetMeta (مصدر/نطاق/أنواع/اكتمال) | SQL |
| `policy_evidence` | أدلة وشروط منظمة/اكتمال؛ مرحلة المسار الهجين | RAG |
| `analysis` | AnalysisPayload أو None | Analyst |
| `report` | ReportPayload أو None | Reporter |
| `warnings` | قائمة WarningItem؛ دمج إضافي دون تكرار عند الإخراج | العقد التي اكتشفت النقص |
| `result_status` | enum موحد من الحالات أدناه | منسق التنفيذ/المخرج الختامي |
| `result_id` | معرف نتيجة خادمي اختياري بعد حفظها | خدمة النتائج |

تستمر reducers لـ `agent_trace`, `citations`, `rag_context` بجمع تحديثات العقد فقط. لا تعيد العقد الحالة كاملة. الحقول المفردة مثل `query_results`, `analysis`, `report` تستبدل عند التحديث؛ القيمة `[]` أو `None` ليست غياب التحديث. كل طلب يبدأ حالة مستقلة؛ لا يعاد استخدام بيانات من طلب سابق دون تحميل موثق. لا تعرض حالة داخلية أو prompts أو SQL خام لمستخدم غير مأذون.

### 5.1 حالة النتيجة

`result_status` = `success | empty | partial | clarification | refused | failed`.

- success: اكتملت العملية المصرح بها.
- empty: التنفيذ صحيح لكن لا صفوف/أدلة مطابقة؛ لا يحول تلقائياً إلى صفر لمؤشر غير محسوب.
- partial: بعض الأجزاء المسموحة متاحة وبعضها تعذر أو ناقص؛ تحذير إلزامي.
- clarification: يحتاج سؤالاً توضيحياً.
- refused: عملية غير مصرح بها أو غير مسموحة.
- failed: تعذر التنفيذ دون مخرجات موثوقة.

يحافظ `error` الداخلي على التوافق؛ المخرج العام يستعمل رسالة آمنة ورمز خطأ منضبط. لا تُسرّب الاستثناءات أو DSN أو أسماء موارد مرفوضة.

## 6. عقود البيانات والتحليل

### 6.1 DatasetMeta — داخلي

- `source_id: str`, `resource_ids: list[str]` (موثقة من الاستعلام المنفذ)، لا أسرار.
- `columns: list[ColumnMeta]` حيث `name`, `label`, `kind` (`number|decimal|date|datetime|category|text|boolean|unknown`), `unit` اختياري.
- `returned_rows: int`, `coverage: complete_for_query | truncated | unknown`.
- `scope_description: str` آمنة؛ توضح الفترة والفلترة وTop-N إذا طلبه المستخدم.
- `is_aggregated: bool | None`: هل النتيجة مجمعة.
- `rows_truncated` الحالي يعني حد تنفيذ، بينما `TablePayload.truncated` قد يكون حد العرض أيضاً. اكتمال query لا يعني اكتمال المؤسسة. الاستعلام Top-N الكامل يعبر عن Top-N فقط.

### 6.2 MetricItem — مخرج عام

- `id: str`, `label: str`, `value: str | None` (تمثيل Decimal عشري دقيق، دون تنسيق الآلاف أو عملة).
- `unit: str | None`, `operation: count|sum|mean|median|min|max|stddev|difference|percent_change|share|other`.
- `scope: str`, `status: computed|undefined|insufficient_data`; `value=None` عند عدم تعريف النتيجة، لا صفر اصطناعي.
- `comparison` اختياري عند المقارنة؛ `previous_value: str | None`, `current_value: str | None`, `previous_label`, `current_label`.
- الحساب عبر decimal/statistics/SQL حسب الحاجة. لا جمع وحدات مختلفة، ولا متوسط لمتوسطات مجمعة دون أوزان، ولا حساب نسبة تغير عند مقام صفر أو غير ذي معنى. سياسة التقريب معلنة؛ تمنع NaN وInfinity. القيمة المالية الدقيقة لا تتغير عبر التحويل إلى float لغرض العرض.

### 6.3 ChartPayload — مخرج عام محايد للمكتبة

```json
{
  "id": "chart-revenue",
  "type": "bar",
  "title": "الإيرادات حسب الفترة",
  "x_label": "الفترة",
  "y_label": "الإيرادات",
  "unit": "YER",
  "categories": ["يناير", "فبراير"],
  "series": [
    {"name": "الإيرادات", "values": [100000, 120000]}
  ]
}
```

- النوع: `line|bar|pie|scatter|histogram`. يمكن تسليم الأنواع الثلاثة الأولى ثم التوسيع وفق الوقت. `id` فريد في النتيجة.
- line/bar: categories وseries متطابقة الأطوال، القيم أعداد محدودة finite أو null لفجوات، مرتبة زمنياً عند line.
- pie: series واحدة، قيم غير سالبة، مجموع موجب، فئات أجزاء من إجمالي واحد معروف؛ لا نسب لأجزاء متداخلة.
- scatter: تستخدم `series[].points: [{x:number,y:number}]` بدلاً من values، وcategories فارغة؛ لا خلط الصيغ.
- histogram: فئات تمثل حدود سلال موثقة غير متداخلة وقيم عددية للتكرار؛ لا تضليل بوحدات المحور.
- حد مقترح 200 نقطة لكل سلسلة و10 سلاسل؛ عند التجميع/الاقتطاع يوضع تحذير وتظل الأرقام الدقيقة من Metrics/الجدول. الأعداد القابلة للعرض ضمن مدى JSON آمن، لا كود ECharts/JS/HTML مولد. الواجهة تختار مكتبة العرض وتدعم RTL.
- إن لم يلائم الرسم البيانات، تكون charts فارغة مع تفسير عند طلب رسم.

### 6.4 AnalysisPayload — مخرج عام

```json
{
  "summary": "ارتفعت الإيرادات بين الفترتين.",
  "metrics": [
    {"id": "growth", "label": "نسبة التغير", "value": "20", "unit": "%", "operation": "percent_change", "scope": "يناير–فبراير", "status": "computed"}
  ],
  "charts": [],
  "outliers": [],
  "coverage": "complete_for_query"
}
```

- `summary` تفسير من الحقائق المتحققة، لا استنتاج سببي دون دليل. عند عدم توفر النموذج تستخدم صياغة حتمية.
- `outliers: list[OutlierItem]`: metric/column label, value (decimal string), observation label آمن، method (مثل IQR)، lower/upper (decimal strings)، interpretation. توثيق طريقة الربيعات والحد الأدنى للعينة في الاختبارات؛ الشذوذ لا يثبت الاحتيال.
- التحذيرات في `warnings` العامة عبر `WarningItem {code, message}`؛ كود مقترح `truncated_data`, `missing_values`, `insufficient_data`, `undefined_ratio`, `partial_result`, `chart_limit`. لا يجوز تعميم عينة مقتطعة.
- يتولى عبدالكريم بناء النماذج والتحقق والحسابات؛ وليد يعرض المخرجات دون إعادة حسابها.

## 7. عقد التقارير والتصدير

`ReportPayload`: `report_id: str | None` (خادمي عند الحفظ)، `title: str`, `summary: str`, `period: str | None`, `sections: list[ReportSection]`, `metrics: list[MetricItem]`, `tables: list[TablePayload]`, `charts: list[ChartPayload]`, `citations: list[CitationItem]`, `warnings: list[WarningItem]`. `ReportSection` عنوان ونص آمنان فقط (لا HTML تنفيذي). لا تكرار للقيم الحسابية من نص النموذج؛ الجداول والرسوم مشتقة من بيانات موثوقة. عندما يعاد استخدام نوع موجود مثل TablePayload أو CitationItem يبقى مصدره واحداً.

تكون هوية المؤسسة والمالك وموارد الأصل وتفويض النتيجة حقولاً داخلية يتحكم فيها الخادم، وليست نصوصاً يقررها Reporter. لا يكشف report_id نتائج مستخدم آخر.
- إنشاء التقرير يتطلب `reports.generate` وكل صلاحيات الأدلة. التصدير يتطلب `reports.export` بالإضافة إلى إعادة التحقق من الأصل.
- نقطة مقترحة بعد توفير تخزين التقرير: `POST /api/v1/reports/{report_id}/export` مع `{"format":"pdf"|"xlsx"|"csv"}`. يعيد الملف مباشرة بنوع MIME صحيح، ولا يقبل صفوفاً يرسلها العميل لتجاوز التفويض. لا روابط عامة ولا تصدير تلقائي عند غياب الإذن. يتفق وليد وعبدالكريم على التخزين قبل تفعيل التنزيل.
- PDF يدعم العربية وRTL والخطوط المرخصة والجداول متعددة الصفحات؛ XLSX يحافظ على التواريخ والأرقام بحدود الدقة؛ CSV UTF-8، يحمي الحقول النصية من formula injection. لا تتضمن الملفات بيانات أكثر مما يملك المستخدم حق الوصول إليه. إن كان المصدر ناقصاً، يوضح الملف حدود البيانات.
- عند فشل التصدير، يبقى التقرير المصرح به متاحاً، ولا يدعي النظام إنشاء ملف غير موجود.

## 8. عقد REST وSSE والواجهة

### 8.1 عقد الطلب

`ChatRequest` الحالي يبقى `question`, `conversation_id?`, `history?` (حد 10). يقترح `prior_result_id?: string|null` عند دعم السياق الخادمي. لا يقبل `tenant_id` أو permissions أو source credentials من العميل. سجل history نص غير موثوق، يستخدم لفهم الإحالة فقط وليس لتنفيذ قرار صلاحية أو استخراج حقيقة رقمية.

### 8.2 امتداد الاستجابة

الحقول الحالية تبقى كما هي في `ChatResponse` و`FinalPayload`: `conversation_id`, `answer`, `route`, `table`, `citations`؛ REST يحتفظ بـ`question`, `agent_trace`، SSE بـ`agents`.

تضاف في كلا المسارين بنفس الأسماء والأنواع:
- `result_status?: ResultStatus` (المخرج الجديد يصدره دائماً؛ العميل القديم يتجاهله).
- `analysis?: AnalysisPayload | null`
- `report?: ReportPayload | null`
- `warnings?: WarningItem[]` (افتراضي [])
- `result_id?: string | null`

تبقى أحداث SSE: `meta → agent_end* → final | error`. لا أحداث جديدة في AK-01. يبنى المخرج النهائي في دالة مشتركة من الحالة النهائية المصرح بها، وتضاف حقول REST/SSE الخاصة دون ازدواج منطق. تجنب جمع `or` الذي يبقي نتيجة سابقة بعد `[]`، وعدم تسريب تفاصيل داخلية ضمن `agent_end.sql` أو `note` أو `error`. لا يضاف AuthorizationContext إلى JSON أو سجل عام.

### 8.3 مثال SSE final (بيانات افتراضية)

```json
{
  "conversation_id": "c-example",
  "answer": "ارتفعت الإيرادات من 100000 إلى 120000، بنسبة 20%.",
  "route": "sql_agent",
  "agents": ["supervisor", "sql_agent", "analyst_agent", "reporter_agent"],
  "table": {"columns": ["period", "revenue"], "rows": [["يناير", 100000], ["فبراير", 120000]], "truncated": false},
  "citations": [],
  "result_status": "success",
  "analysis": {
    "summary": "ارتفاع بين الفترتين دون تحديد سبب من البيانات وحدها.",
    "metrics": [{"id": "growth", "label": "نسبة التغير", "value": "20", "unit": "%", "operation": "percent_change", "scope": "يناير–فبراير", "status": "computed"}],
    "charts": [{"id": "chart-revenue", "type": "bar", "title": "الإيرادات", "x_label": "الفترة", "y_label": "الإيرادات", "unit": null, "categories": ["يناير", "فبراير"], "series": [{"name": "الإيرادات", "values": [100000, 120000]}]}],
    "outliers": [],
    "coverage": "complete_for_query"
  },
  "report": null,
  "warnings": [],
  "result_id": null
}
```

لا يدعي المثال حفظ نتيجة أو تنفيذ استعلام حقيقي. توحد نماذج Pydantic، وتحدث `frontend/src/types/index.ts` و`ChatMessage` ومرور `onFinal` وتخزين الرسالة والعرض وPlayground. لا يعتمد العميل على parsing نص الإجابة لاستخراج الأرقام. لا تكسر حقول SSE الجديدة العميل السابق.

## 9. إدارة السياق والمخرجات السابقة

وليد يوفر مستودع المحادثات والنتائج الخادمي وربطها بـ tenant/user/membership/conversation، وعبدالكريم يوفر تمرير المراجع الموثوقة إلى الوكلاء. تحفظ الموارد المستخدمة وأوقات الإنشاء ومؤشرات اكتمال البيانات مع النتيجة. عند الطلب التالي يراجع الخادم الملكية والمنح الحالية والموارد النشطة، ويعيد فقط الجزء المأذون أو يرفض إعادة الاستخدام. إذا تغير تصنيف المورد أو سحبت الصلاحية لا يعتمد على النص التاريخي. لا حفظ أسرار اتصال أو AuthorizationContext كاملاً. لا استخدام localStorage للبيانات الحساسة؛ فصل/مسح التخزين القديم عند تبديل الحساب. إن لم تتوفر خدمة النتائج، تعاد عملية جلب البيانات المأذونة أو يطلب التوضيح بدلاً من التخمين.

## 10. عقد هندسة الأوامر ومصنع النماذج

| العقدة / مفتاح التوجيهات | دور `get_llm` |
|---|---|
| supervisor | supervisor |
| sql_agent | sql |
| rag_agent | rag |
| analyst_agent | analyst |
| reporter_agent | reporter |

يستدعي كل وكيل `effective_instructions(agent_key)` كإرشادات إضافية تحت القواعد الأساسية، مع اختبار أن تعديلها يطبق على مسار التخطيط/التفسير المقصود. لا تقبل التوجيهات أسماء أدوات جديدة أو صلاحيات أو أوامر تنفيذ حرة. يضيف عبدالكريم Analyst ويصل تخطيط Supervisor ويصحح Reporter؛ وليد يتيح واجهة وصلاحيات مخصصة، ومحمد نجيب يحسن النصوص ويختبرها على بيانات اصطناعية. لا تغيير مصنع النماذج أو مزود pgvector دون ADR. ينبغي تثبيت إعداد المزوّد وسياق الطلب خلال التنفيذ لتفادي تغييرات الإعدادات المتزامنة؛ حل ذلك يراجع مع وليد.

## 11. تقسيم الملكية والعمل المتوازي

| المسؤول | يسلّم | لا يكرر |
|---|---|---|
| عبدالكريم | تخطيط المسارات، AgentState، التحليل، التقارير، تكامل أدوات SQL/RAG، عقود المخرجات | محرك إدارة الصلاحيات أو تصميم الواجهة |
| وليد | Principal والتفويض والمنح الدلالية ومصادر الاتصال والتخزين الخادمي وواجهة العقود | محرك الحساب أو إعادة تصميم الوكلاء |
| محمد نجيب | توجيهات محسنة وأمثلة وتقييم | قواعد الأمان أو بناء الوكلاء |
| أحمد | تحديث الوثيقة وفق ما اعتمد ونفذ، وجمع أدلة الاختبار | أعمال هندسية رئيسية |
| قائد المشروع | مراجعة واعتماد التغييرات المشتركة | لا تعتبر هذه المسودة موافقة مسبقة |

الملفات المشتركة المحكومة: `agents/state.py`, `agents/graph.py`, `agents/supervisor.py`, `schemas/chat.py`, `core/events.py`, `llm/provider.py`, `api/v1/router.py`، وعقود واجهة TS المتناظرة. يراجع قائد المشروع أيضاً نقطة الدخول والخدمات الأمنية ذات الصلة.

## 12. خطة اختبارات قبول AK-01 (لم تنفذ)

- [ ] مراجعة واعتماد أسماء الحقول والأنواع والقيم الفارغة ومسؤولية الكتابة.
- [ ] الاتفاق على واجهة خدمة التفويض والمصدر والمستندات مع وليد؛ اعتماد أسماء الصلاحيات والأدوار.
- [ ] الاتفاق على عرض ChartPayload وReportPayload وعقد الرسالة مع وليد.
- [ ] حفظ نماذج fixture مشتركة JSON للمخرجات الجديدة بعد اعتماد العقد.
- [ ] إضافة اختبارات Pydantic وTypeScript ترفض القيم الخاطئة/NaN/أطوال الرسم المتباينة وتقبل الحقول الاختيارية.
- [ ] الحفاظ على اختبارات `test_catalog_contract.py`, `test_events.py`, `test_table_payload.py`, `test_supervisor_orchestration.py`، `test_chat.py`, `test_stream.py`, `test_sprint2_e2e.py` و`sse-client.test.ts`؛ أي تعديل متعمد يتطلب مراجعة.
- [ ] اختبار SQL→Analyst→Reporter والهجين RAG→SQL→Analyst→Reporter، وعدم تشغيل Analyst بلا بيانات أو SQL عند غياب معيار لازم.
- [ ] اختبار التطابق بين REST وSSE في الجداول والمصادر والتحليل والتقارير، وعدم بقاء نتائج قديمة بعد تحديث فارغ، وعدم وجود final وerror معاً.
- [ ] اختبار `reporter` الحقيقي باستخدام LLM fake (دون اتصال) لإثبات أن الدور الصحيح يصل إلى المصنع.
- [ ] اختبار غياب Principal ونطاق فارغ ومؤسستين ومصدرين بنفس اسم المشهد، وسحب المنحة أثناء طلب جديد/تصدير، وفلترة RAG قبل top-k، وتعطل الكتالوج بلا fallback مؤسسي.
- [ ] اختبار نتيجة كاملة ومقتطعة، صفر مقام، قيم null، أرقام مالية، وحدات مختلفة، وعينة شذوذ صغيرة.
- [ ] عدم ظهور DSN أو prompts أو مقاطع غير مخولة في trace أو errors أو exports أو سياق LLM.
- [ ] تشغيل اختبارات الارتداد في CI ووضع mock، ثم اختبار حقيقي مع PostgreSQL/pgvector والنموذج المحلي وفق بيئة الفريق.

تقييم SQL وفق `evaluation/README.md` (دقة التنفيذ ≥90%، لا تسريب، Golden Dataset المعتمد). زمن الاستجابة يقاس وفق فئات الطلب في الوثيقة، مع توضيح اختلاف هدف ≤3 ثوانٍ في README عن NFR-01 للعمليات المعقدة المحلية (≤15 ثانية). لا نعتمد أرقاماً جديدة للتوجيه أو RAG قبل موافقة الفريق وإضافة حالات إلى مجموعة التقييم.

## 13. مراحل الدمج المقترحة

1. AK-01: مراجعة واعتماد هذه الوثيقة؛ لا تعديل تنفيذي قبل اعتماد العقود المتنازع عليها.
2. PR العقود: Pydantic وAgentState وTS والـfixtures واختبارات التوافق، مع الحقول الاختيارية.
3. PRs تنفيذ متوازية: المشرف والمخطط؛ التحليل والرسوم؛ التفويض/SQL/RAG؛ التقارير والتصدير؛ السياق والتوجيهات.
4. الدمج على dev بعد مراجعة القائد واجتياز CI. لا تفعيل المسارات المؤسسية على بيانات حقيقية قبل استكمال الأمان.
5. توثيق المتطلبات المنجزة فعلاً. تترك تحسينات الأداء الموسعة وسجل التدقيق الشامل والنشر للسبرنت الرابع وفق خطة المشروع.

## المراجع

جميع ملفات الكود أدناه تشير إلى الالتزام الذي تمت مراجعته:

- [ADR-004](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/docs/adr/ADR-004-shared-contracts.md)
- [ADR-003](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/docs/adr/ADR-003-sse-event-contract.md)
- [ADR-008](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/docs/adr/ADR-008-unified-ai-and-pgvector.md)
- [AgentState](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/agents/state.py)
- [Graph](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/agents/graph.py)
- [Reporter](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/agents/reporter_agent.py)
- [LLM provider](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/llm/provider.py)
- [Principal](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/services/onboarding/governance/identity.py)
- [Chat schemas](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/schemas/chat.py)
- [SSE](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/core/events.py)
- [Frontend types](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/frontend/src/types/index.ts)
- [Catalog search repository](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/backend/app/services/onboarding/indexing/repository.py)
- [Evaluation](https://github.com/abodAla/Bayan/blob/15ce17bb4ec2e6445d3348e3cc97be7bf9d1ad2f/evaluation/README.md)
- [متطلبات مشروع التخرج](https://github.com/GP-Project-ust/Bayan-Documentation/blob/main/chapters/chapter3/sec3_requirements.tex)

**ملاحظة:** هذه مسودة قرار معمارية لا كود تنفيذي. مراجعة المصدر فقط؛ لم يُشغّل النظام أو CI ولم تُعدّل العقود الحالية.
