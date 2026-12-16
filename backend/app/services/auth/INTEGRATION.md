# AK-02 through AK-04 integration handoff — Issue #64

## سجل تسليم 16 ديسمبر 2026

استُخدمت قاعدة الجامعة التجريبية للتحقق في هذه المرحلة. وبقرار عبدالكريم تأجّل ربط Odoo المؤسسي واختباره وإعادة فهرسة بياناته السابقة. ينتظر تكامل الملفات المشتركة مراجعة أحمد على الفرع الشخصي. [مسودة طلب السحب](https://github.com/abodAla/Bayan/pull/2)

| البند | ما نُفّذ وكيف جرى التحقق منه |
|---|---|
| AK-02 | اختبارات الجلسات والصلاحيات وإدارة العضويات تغطّي عزل المؤسسات ومنع رفع الصلاحيات. |
| AK-03 | اختبارات التقنيع تتتبّع الحقول الحساسة عبر الأسماء المستعارة و`WITH` غير التكرارية و`UNION ALL`. يقتصر `UNION` الذي يحذف التكرار على المخرجات العامة. |
| AK-04 | اختبارات سجل التدقيق تغطّي حفظ الأحداث في PostgreSQL، وتصفية السجل، وتصدير CSV ضمن مؤسسة صاحب الصلاحية. |

في اختبار التكامل قرأ الحساب `bayan_reader` مشهد الطلاب في قاعدة تجريبية تضم 500 طالب. طابق العدد عبر بوابة SQL العدد المباشر، ووصل البريد والهاتف مقنّعين في الصفوف الخمسة المسترجعة. رُصدت عمليتا القراءة في سجل التدقيق، وأظهرت معاينة الفهرسة التالية صفر عناصر لإعادة البناء أو الاستبعاد. [التزام الاختبار](https://github.com/abodAla/Bayan/commit/169b0a92e6da82f9eee6d0fd47780819fc95cd66)

نجح 670 اختبارًا للخلفية و149 للواجهة. تخطّى التشغيل اختبارين لمستودع استيراد المستندات واختبارًا لقاعدة اللوجستيات التجريبية. نجح أيضًا فحص Ruff وبناء الواجهة وفحص الترميز والأسرار. [نتيجة GitHub Actions](https://github.com/abodAla/Bayan/actions/runs/49738723387)

## Implemented within the auth/users ownership boundary

- Sessions bind to an active user and exact tenant membership. Revoked,
  expired, ambiguous and legacy unbound sessions fail authentication.
- Member storage is scoped to the authenticated tenant; writes serialize
  on a tenant-specific transaction lock and revoke only the affected
  membership's sessions. Owner/admin manage institutional roles.
- GET / POST / PATCH under `/api/v1/users` are wired by the pre-existing router.
- Empty or malformed restricted-role view grants now resolve to an empty
  list, not a wildcard. Only owner/admin can receive the `None` entitlement.
  Technical bootstrap roles do not receive institutional SQL grants.
- An empty grant is a valid configuration (no SQL views). This supersedes
  the temporary nonempty-grant requirement used during AK-02.05–12.
- `ResourceAuthorization` provides explicit chat/document/report/conversation
  permission and tenant checks. For private conversations/reports it also
  requires matching ownership.
- `resolve_query_scope(principal, source_id=..., repository=..., grant_store=...)`
  checks the live tenant/source catalog and its dependencies. Pass a
  `RestrictedGrantStore` backed by the current auth repository to enable
  explicit Restricted approvals. See [the policy contract](security/README.md).
  Stop on an empty scope or an authorization error. Use `scope.catalog`
  directly and call `scope.require_views` with every resolved relation.

## Agent integration and remaining deployment work

The branch connects REST and SSE to the guarded SQL agent and checks public
RAG access using the server identity. The agent receives a restricted
catalog before generation and publishes masked results ahead of analysis,
report synthesis, history or streaming. Protected ADR-004/011 files remain
unchanged. See [source configuration and limitations](security/README.md).

| Consumer | Remaining integration work |
|---|---|
| Tenant connector | Configure an institutional reader or bind the verified per-tenant registry. Institutional Odoo validation is deferred. |
| Semantic catalog | Defer historical Odoo reindexing until institutional integration resumes. |
| Conversations and documents | Keep tenant, owner and upload checks on the separate management and download endpoints. |
| Reports | Enforce export permission and tenant/owner checks when the export service is implemented. |
| Audit | Review retention and restrict direct table privileges in production. The API permits listing and export only. |

## Shared changes for Ahmed's review

The personal branch is based on upstream dev at 879aea7. Review commit
344e000991e224212c1d85486d4bb99f2b931a16 separately before team integration.

| Files under backend | What to check |
|---|---|
| app/api/v1/endpoints/chat.py and stream.py | Both enter AgentAccess with a server principal. Preserve the request context for every SSE step. |
| app/agents/sql_agent.py | Keep query execution on QueryGateway and retain masked rows and a literal-free preview. |
| app/agents/rag_agent.py and reporter_agent.py | Verify public retrieval scope and redaction before model calls. |
| app/services/onboarding/indexing/builder.py | Verify classification, lineage, sample exclusion and reindex the approved sources. |
| tests/test_sql_agent.py and test_stream.py | Preserve the explicit grants and authenticated graph fixtures. |

The later changes use the registered audit router and the auth service.
No new graph fields, events, state keys or routing edges are needed.

## AK-04 audit API

Schema initialization adds bay_audit_logs and seeds audit.read and
audit.export for single-role owner and admin memberships. The same live
session, role and tenant checks apply to JSON and CSV. These GET requests
use the existing Bearer session.

- GET /api/v1/audit returns a newest-first array.
- GET /api/v1/audit/export.csv returns the same filtered page in UTF-8 with BOM.
- Filters include user_id (actor), event_type, decision, date_from and
  date_to (inclusive UTC dates), limit (1–1000, default 100), and offset.
  Reuse the first X-Audit-As-Of header as the as_of parameter on subsequent
  pages to exclude later events including reads of the audit log.
- Clients cannot select a tenant. The optional X-Bayan-Tenant-Id header
  must match the authenticated institution.

Admin mutations and grant changes share their PostgreSQL transaction
with the audit write. An audit write failure stops the mutation or SQL
release. SQL records contain only the checked statement structure with opaque
identifiers, without literal values or comments. Denied proposals have no SQL.
A server-generated request_id links queries to the REST or SSE summary.
Trace steps retain only agent name, status and elapsed milliseconds.
Aborted streams record cancellation when the generator closes. Unauthenticated
requests have no trusted tenant and never create tenant events. This table
does not replace operational logging or the separate onboarding activity log.
In-memory repositories keep events only for the lifetime of the repository.

## Institutional rollout (deferred)

Configure the trusted resolver described in security/README.md. Keep the
institutional reader disabled for end users during migration. Use a tested
platform backup, an approved active workflow snapshot and the embedding
configuration for that platform. Resolve pending schema changes in the
onboarding workflow first. Run this code inside the authenticated server
using the existing workflow service, never a client-provided catalog.

```python
maintenance = auth_service.source_maintenance(
    resolver=getattr(app.state, "bayan_query_source", None)
)
review = maintenance.reindex(principal, workflow, organization_id=organization_id)
# Review the scoped counts and confirm the source mapping before applying.
result = maintenance.reindex(principal, workflow, organization_id=organization_id, apply=True)
verified_views = maintenance.check(principal)
```

The preview reads existing index states without embedding or writing index
rows. It records an audit event. Apply reuses unchanged vectors, retires
superseded entries for the configured source and verifies the active hashes.
The indexer commits in batches. On failure keep traffic disabled, fix the
source or workflow and rerun. Retired records and backups still require a
retention decision. Check a second preview for zero rebuilds and retirements.
Review changed Restricted approvals before issuing new grants.

The reader probe checks visible views, names and read privileges with LIMIT 0
and rejects a superuser, RLS bypass or write grants on these views. It does
not certify all database permissions or prove the source is the right Odoo
instance. The integration lead must confirm the actual mapping and test a
known aggregate and a masked field against the authorized institution.

## Deployment notes

Review existing membership/email duplicates before migration; the additive
schema change refuses duplicates instead of deleting them. Existing sessions
without membership_id require sign-in again. The first institutional owner
must be explicitly provisioned by a deployment operator using bootstrap_owner;
there is no automatic promotion. Keep any separate technical platform admin
needed for global provider settings. Do not execute provisioning against a
production database without the lead's approval.

Regression adjustments: old chat protection tests asserted an unsafe wildcard
for empty viewer grants and technical admins. Those assertions were updated.
The positive live SQL stream test now supplies an explicit institutional viewer
grant, preserving the actual SQL table test. No protected runtime file changed.
