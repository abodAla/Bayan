"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Download, RefreshCw } from "lucide-react";
import {
  auditQuery, decisions, emptyFilters, events, pageSize, request,
  type AuditEvent, type Filters,
} from "@/lib/institution/admin";
import { Pager } from "./Pager";

const dateTime = new Intl.DateTimeFormat("ar", {dateStyle: "medium", timeStyle: "short"});

export function AuditPanel({report}: {report: (error: unknown) => string}) {
  const [draft, setDraft] = useState<Filters>(emptyFilters);
  const [filters, setFilters] = useState<Filters>(emptyFilters);
  const [offset, setOffset] = useState(0);
  const [version, refresh] = useState(0);
  const boundary = useRef("");
  const [rows, setRows] = useState<AuditEvent[]>([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    setError(""); setExportError(""); setBusy(true); setRows([]);
    async function read() {
      try {
        const response = await request("/audit?" + auditQuery(filters, offset, boundary.current), {signal: abort.signal});
        const data: AuditEvent[] = await response.json();
        if (!abort.signal.aborted) {
          // On a separate API origin the custom header may be hidden by CORS.
          boundary.current ||= response.headers.get("X-Audit-As-Of") || data[0]?.occurred_at || "";
          setRows(data);
        }
      } catch(e) { if (!abort.signal.aborted) setError(report(e)); }
      finally { if (!abort.signal.aborted) setBusy(false); }
    }
    void read();
    return () => abort.abort();
  }, [filters, offset, version, report]);
  function apply(next: Filters) {
    boundary.current = ""; setOffset(0); setFilters({...next}); refresh(n => n + 1);
  }
  function submit(e: FormEvent) { e.preventDefault(); apply(draft); }
  async function download() {
    setExporting(true); setExportError("");
    try {
      const r = await request("/audit/export.csv?" + auditQuery(filters, offset, boundary.current, true));
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a");
      a.href = url; a.download = "bayan-audit-page-" + (1 + offset/pageSize) + ".csv";
      document.body.appendChild(a); a.click(); a.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch(e) { setExportError(report(e)); } finally { setExporting(false); }
  }
  function change(key: keyof Filters, value: string) { setDraft(prev => ({...prev, [key]: value})); }
  return <section className="in-card" aria-labelledby="audit-title">
    <div className="in-heading"><h2 id="audit-title">أحداث المؤسسة</h2><div className="in-actions">
      <button className="in-icon" aria-label="تحديث سجل التدقيق" disabled={busy} onClick={() => apply(filters)}><RefreshCw size={16}/></button>
      <button className="in-secondary" disabled={busy || exporting || !rows.length} onClick={download}><Download size={16}/>{exporting ? "جارٍ التصدير…" : "تصدير الصفحة CSV"}</button>
    </div></div>
    <form className="in-filters" onSubmit={submit}>
      <label>نوع العملية<select value={draft.event_type} onChange={e => change("event_type",e.target.value)}><option value="">كل العمليات</option>{Object.entries(events).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>القرار<select value={draft.decision} onChange={e => change("decision",e.target.value)}><option value="">كل القرارات</option>{Object.entries(decisions).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>معرّف المنفّذ<input dir="ltr" value={draft.user_id} maxLength={200} onChange={e=>change("user_id",e.target.value)}/></label>
      <label>من تاريخ (UTC)<input type="date" value={draft.date_from} max={draft.date_to || undefined} onChange={e=>change("date_from",e.target.value)}/></label>
      <label>إلى تاريخ (UTC)<input type="date" value={draft.date_to} min={draft.date_from || undefined} onChange={e=>change("date_to",e.target.value)}/></label>
      <div className="in-actions"><button className="in-primary" type="submit">تطبيق</button>
        <button className="in-link" type="button" onClick={()=>{setDraft(emptyFilters);apply(emptyFilters);}}>مسح</button></div>
    </form>
    {exportError && <div className="in-error" role="alert">{exportError}</div>}
    {busy ? <p className="in-message" role="status">جارٍ تحميل السجل…</p> : error ? <div className="in-error" role="alert">{error}</div>
      : !rows.length ? <p className="in-message">لا توجد أحداث تطابق هذه الفلاتر.</p>
      : <div className="in-audit">{rows.slice(0,pageSize).map(row => <details key={row.event_id}>
        <summary><b>{events[row.event_type] ?? row.event_type}</b><span className={"in-badge " + (row.decision==="allowed"?"is-ok":"")}>{decisions[row.decision] ?? row.decision}</span>
          <time dateTime={row.occurred_at}>{dateTime.format(new Date(row.occurred_at))}</time></summary>
        <dl><dt>المنفّذ</dt><dd dir="auto">{row.actor}</dd><dt>المدة</dt><dd>{row.duration_ms} مللي ثانية</dd>
          <dt>عدد الصفوف</dt><dd>{row.rows_count}</dd>
          {row.target_user_id && <><dt>الموظف المعني</dt><dd dir="ltr">{row.target_user_id}</dd></>}
          {row.request_id && <><dt>معرّف الطلب</dt><dd dir="ltr">{row.request_id}</dd></>}
          {row.sql_query && <><dt>بنية الاستعلام</dt><dd><code dir="ltr">{row.sql_query}</code></dd></>}
          {row.agent_trace.length>0 && <><dt>مسار الوكلاء</dt><dd><ol>{row.agent_trace.map((s,i)=><li key={i}><bdi>{s.agent}</bdi> · {s.status} · {s.duration_ms} مللي ثانية</li>)}</ol></dd></>}
        </dl></details>)}</div>}
    <Pager size={pageSize} offset={offset} next={rows.length>pageSize} busy={busy || exporting} change={setOffset}/>
  </section>;
}
