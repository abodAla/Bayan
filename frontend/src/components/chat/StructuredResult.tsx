"use client";

import React, { useState } from "react";
import { AlertTriangle, ArrowUpRight, BarChart3, ChevronDown, FileText, LockKeyhole,
  Table2 } from "lucide-react";
import type { AnalysisPayload, ChatMessage, ChartPayload, MetricItem, OutlierItem,
  ReportPayload, WarningItem } from "@/types";
import { hidesEvidence } from "@/lib/chat/structured-result";
import { AnalyticsChart } from "./AnalyticsChart";
import { ResultsTable } from "./ResultsTable";
import { CitationsList } from "./CitationsList";

const COVERAGE = {
  complete_for_query: "مكتمل ضمن الاستعلام",
  truncated: "صفوف مقتطعة",
  unknown: "التغطية غير مؤكدة",
};
const METRIC_STATE = {
  computed: "محسوب",
  undefined: "غير معرّف",
  insufficient_data: "بيانات غير كافية",
};

function Warnings({ items }: { items: WarningItem[] }) {
  const warnings = Array.from(new Map(
    items.filter((item) => item && typeof item.message === "string")
      .map((item) => [item.code + "|" + item.message, item]),
  ).values());
  if (!warnings.length) return null;
  return <aside className="ba-warnings" aria-label="قيود وتنبيهات النتيجة">
    <AlertTriangle size={18} aria-hidden="true" />
    <div><h4>قيود يجب مراعاتها</h4>
      <ul>{warnings.map((warning, index) => <li key={index}>{warning.message}</li>)}</ul>
    </div>
  </aside>;
}

function MetricCard({ metric }: { metric: MetricItem }) {
  const computed = metric.status === "computed" && typeof metric.value === "string";
  return <article className="ba-metric">
    <h4>{metric.label}</h4>
    <div className="ba-metric-value">
      {computed ? <bdi dir="ltr">{metric.value}</bdi> : <span className="ba-unavailable">—</span>}
      {computed && metric.unit && <span className="ba-unit">{metric.unit}</span>}
    </div>
    {!computed && <span className="ba-metric-status">{METRIC_STATE[metric.status]}</span>}
    <p>{metric.scope}</p>
    {metric.comparison && <dl className="ba-comparison">
      <div><dt>{metric.comparison.previous_label}</dt>
        <dd><bdi dir="ltr">{metric.comparison.previous_value ?? "—"}</bdi></dd></div>
      <ArrowUpRight size={14} aria-hidden="true"/>
      <div><dt>{metric.comparison.current_label}</dt>
        <dd><bdi dir="ltr">{metric.comparison.current_value ?? "—"}</bdi></dd></div>
    </dl>}
  </article>;
}

function Metrics({ metrics }: { metrics: MetricItem[] }) {
  const [all, setAll] = useState(false);
  if (!metrics.length) return null;
  // Keep server order; don't choose a misleading winner or recalculate a number.
  const shown = all ? metrics : metrics.slice(0, 6);
  return <section className="ba-block" aria-label="المؤشرات الإحصائية">
    <div className="ba-section-head"><h3>المؤشرات الإحصائية</h3><span>{metrics.length} مؤشر</span></div>
    <div className="ba-metric-grid">{shown.map((metric, i) =>
      <MetricCard key={metric.id + "-" + i} metric={metric} />)}</div>
    {metrics.length > 6 && <button type="button" className="ba-more"
      aria-expanded={all} onClick={() => setAll((value) => !value)}>
      {all ? "عرض أقل" : "عرض المؤشرات كلها (" + metrics.length + ")"}
      <ChevronDown size={15} style={{ transform: all ? "rotate(180deg)" : undefined }}/>
    </button>}
  </section>;
}

function Charts({ charts }: { charts: ChartPayload[] }) {
  if (!charts.length) return null;
  return <section className="ba-block" aria-label="الرسوم البيانية">
    <div className="ba-section-head"><h3>الرسوم البيانية</h3><span>{charts.length} رسم</span></div>
    <div className="ba-chart-stack">{charts.map((chart, i) =>
      <AnalyticsChart key={chart.id + "-" + i} chart={chart} />)}</div>
  </section>;
}

function Outliers({ items }: { items: OutlierItem[] }) {
  if (!items.length) return null;
  return <section className="ba-block" aria-label="القيم الشاذة">
    <div className="ba-section-head"><h3>القيم الشاذة</h3><span>{items.length} تفاصيل مسترجعة</span></div>
    <p className="ba-muted">مؤشرات للمراجعة وفق الحدود الإحصائية، وليست إثباتًا لوجود خطأ أو مخالفة.</p>
    <div className="ba-data-scroll" tabIndex={0} aria-label="تفاصيل القيم الشاذة">
      <table className="ba-data-table ba-outlier-table">
        <thead><tr>{["المؤشر / المشاهدة", "القيمة", "الحد الأدنى", "الحد الأعلى", "المنهجية والتفسير"]
          .map((label) => <th scope="col" key={label}>{label}</th>)}</tr></thead>
        <tbody>{items.map((item, index) => <tr key={index}>
          <td><strong>{item.metric_label}</strong><small>{item.observation_label}</small></td>
          <td><bdi className="ba-outlier-value" dir="ltr">{item.value}</bdi></td>
          <td><bdi dir="ltr">{item.lower}</bdi></td>
          <td><bdi dir="ltr">{item.upper}</bdi></td>
          <td><small>{item.method}</small>{item.interpretation}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </section>;
}

function AnalysisView({ analysis, message }: { analysis: AnalysisPayload; message: ChatMessage }) {
  return <>
    <div className="ba-intro">
      <span className="ba-coverage" data-coverage={analysis.coverage}>
        {COVERAGE[analysis.coverage] || "التغطية غير مؤكدة"}
      </span>
      <p className="ba-summary">{analysis.summary}</p>
    </div>
    <Metrics metrics={analysis.metrics ?? []} />
    <Charts charts={analysis.charts ?? []} />
    <Outliers items={analysis.outliers ?? []} />
    {message.table && <section className="ba-block">
      <div className="ba-section-head"><h3>البيانات المسترجعة</h3></div>
      <ResultsTable table={message.table} allowExport={false} />
    </section>}
    <CitationsList citations={message.citations} />
  </>;
}

function ReportView({ report }: { report: ReportPayload }) {
  return <>
    <div className="ba-intro">
      <div className="ba-report-meta"><FileText size={16}/> تقرير منظم
        {report.period && <span> · {report.period}</span>}</div>
      <h3 className="ba-report-title">{report.title}</h3>
      <p className="ba-summary">{report.summary}</p>
    </div>
    <Metrics metrics={report.metrics ?? []} />
    <Charts charts={report.charts ?? []} />
    {!!report.sections?.length && <section className="ba-block">
      <div className="ba-section-head"><h3>أقسام التقرير</h3></div>
      <div className="ba-report-sections">{report.sections.map((section, index) =>
        <details key={index} open={index < 2 ? true : undefined}>
          <summary><span className="ba-section-index">{String(index + 1).padStart(2, "0")}</span>
            <span>{section.title}</span><ChevronDown size={16}/></summary>
          <p>{section.text}</p>
        </details>)}</div>
    </section>}
    {(report.tables ?? []).map((table, index) => <section className="ba-block" key={index}>
      <div className="ba-section-head"><h3>جدول التقرير {index + 1}</h3></div>
      <ResultsTable table={table} allowExport={false} />
    </section>)}
    <CitationsList citations={report.citations} />
    <div className="ba-export-note">
      <LockKeyhole size={17} aria-hidden="true"/>
      <div><strong>التصدير المؤسسي</strong>
        <p>تنزيل PDF وExcel وCSV غير مفعّل حتى اكتمال ربط التخزين والتفويض الخادمي.</p>
      </div>
    </div>
  </>;
}

export function StructuredResult({ message }: { message: ChatMessage }) {
  const [view, setView] = useState<"analysis" | "report">(message.report ? "report" : "analysis");
  const denied = hidesEvidence(message.result_status);
  const analysis = denied ? null : message.analysis;
  const report = denied ? null : message.report;
  const warnings = [...(message.warnings ?? []), ...(report?.warnings ?? [])];
  if (!analysis && !report) return <Warnings items={warnings}/>;
  const active = view === "report" && report ? "report" : analysis ? "analysis" : "report";
  return <section className="ba-result" dir="rtl" aria-label="مساحة النتائج المنظمة">
    <header className="ba-result-header">
      <div className="ba-result-identity">
        <span className="ba-result-icon"><BarChart3 size={21}/></span>
        <div><span className="ba-eyebrow">بيان / النتائج</span>
          <h2>مساحة التحليل والتقارير</h2></div>
      </div>
      <span className="ba-live-label">عرض الجلسة الحالية</span>
    </header>
    {!!analysis && !!report && <nav className="ba-result-nav" aria-label="أقسام النتيجة">
      <button type="button" aria-pressed={active === "analysis"} onClick={() => setView("analysis")}>
        <BarChart3 size={16}/> التحليل
      </button>
      <button type="button" aria-pressed={active === "report"} onClick={() => setView("report")}>
        <FileText size={16}/> التقرير
      </button>
    </nav>}
    <Warnings items={warnings}/>
    <div className="ba-result-content">
      {active === "report" && report ? <ReportView report={report}/>
        : analysis ? <AnalysisView analysis={analysis} message={message}/> : null}
    </div>
    <footer className="ba-result-footer"><Table2 size={14}/> نطاق العرض: البيانات المسترجعة في الطلب الحالي فقط.</footer>
  </section>;
}
