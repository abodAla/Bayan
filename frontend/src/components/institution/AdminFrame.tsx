"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ChevronLeft, ScrollText, ShieldCheck, Users } from "lucide-react";
import { AppShell } from "@/components/layout";
import type { AuthPrincipal } from "@/lib/auth";
import { TOKEN_KEY } from "@/lib/auth-token";
import { AdminError, errorText, isManager, request, roles, type Role } from "@/lib/institution/admin";
import { MemberPanel } from "./MemberPanel";
import { AuditPanel } from "./AuditPanel";
import "./institution.css";

export function AdminFrame({ section }: {section: "members" | "audit"}) {
  const router = useRouter();
  const [identity, setIdentity] = useState<AuthPrincipal | null>(null);
  const [error, setError] = useState("");
  const [revision, reload] = useState(0);
  const path = "/settings/" + section;
  const report = useCallback((e: unknown) => {
    if (e instanceof AdminError && e.status === 401) {
      setIdentity(null);
      router.replace("/login?next=" + encodeURIComponent(path));
    }
    return errorText(e);
  }, [path, router]);
  useEffect(() => {
    const abort = new AbortController();
    setIdentity(null); setError("");
    request("/auth/me", {signal: abort.signal}).then(r => r.json()).then(({principal}) => {
      if (!abort.signal.aborted) setIdentity(principal);
    }).catch(e => { if (!abort.signal.aborted) setError(report(e)); });
    const onStorage = (event: StorageEvent) => {
      if (!event.key || event.key === TOKEN_KEY) { setIdentity(null); reload(n => n + 1); }
    };
    window.addEventListener("storage", onStorage);
    return () => { abort.abort(); window.removeEventListener("storage", onStorage); };
  }, [report, revision]);

  return <AppShell mode="chat" layoutClassName="feature-layout" workspaceClassName="feature-workspace">
    <div className="institution">
      <nav className="institution-crumb" aria-label="مسار الصفحة"><Link href="/settings">الإعدادات</Link><ChevronLeft size={14}/>إدارة المؤسسة</nav>
      <header className="institution-hero">
        <div><p><ShieldCheck size={17}/> إدارة المؤسسة</p>
          <h1>{section === "members" ? "إدارة الموظفين" : "سجل التدقيق"}</h1>
          <span>{section === "members" ? "أضف موظفًا وحدّد دوره والمشاهد التي يستطيع الاستعلام عنها." : "تتبّع عمليات المؤسسة وقرارات الوصول، وصدّر الأحداث التي تحتاجها."}</span>
        </div>
        {identity && <div className="institution-context"><span>المؤسسة الحالية</span><b dir="auto">{identity.tenant_id}</b>
          <small>{roles[identity.roles[0] as Role] ?? "حساب المنصة"}</small></div>}
      </header>
      <nav className="institution-tabs" aria-label="إدارة المؤسسة">
        <Link href="/settings/members" aria-current={section === "members" ? "page" : undefined}><Users size={17}/>الموظفون</Link>
        <Link href="/settings/audit" aria-current={section === "audit" ? "page" : undefined}><ScrollText size={17}/>سجل التدقيق</Link>
      </nav>
      {!identity ? <div className="in-message" role="status">{error || "جارٍ التحقق من الجلسة…"} {error && <button className="in-link" onClick={() => reload(n => n + 1)}>إعادة المحاولة</button>}</div>
        : !isManager(identity) ? <div className="in-message" role="alert">هذه المساحة متاحة لمالك المؤسسة ومسؤولها. <Link href="/settings">العودة إلى الإعدادات</Link></div>
        : section === "members" ? <MemberPanel key={identity.user_id} user={identity} report={report}/>
        : <AuditPanel key={identity.user_id} report={report}/>}
    </div>
  </AppShell>;
}
