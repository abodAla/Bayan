import React from "react";
import { renderToString } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { ChartPayload, ChatMessage } from "@/types";
import { AnalyticsChart } from "../AnalyticsChart";
import { AnalysisWelcome } from "../AnalysisWelcome";
import { AssistantMessage } from "../AssistantMessage";
import { chartObservations, axisBounds, lineSegments, pieFractions } from "@/lib/chat/chart-data";

const bar: ChartPayload = {
  id: "bar", type: "bar", title: "الإيرادات", categories: ["يناير", "فبراير"],
  series: [{ name: "الإيرادات", values: [10, 20] }],
};
const message: ChatMessage = {
  id: "m", role: "assistant", timestamp: 1, content: "نص",
  result_status: "partial", warnings: [{ code: "coverage", message: "تحذير اختبار" }],
  analysis: {
    summary: "ملخص تحليلي", coverage: "truncated",
    metrics: [
      { id: "exact", label: "المبلغ الدقيق", value: "9007199254740993.12345",
        operation: "sum", scope: "الصفوف", status: "computed" },
      { id: "missing", label: "مؤشر غير متاح", value: null,
        operation: "mean", scope: "الصفوف", status: "undefined" },
    ],
    charts: [bar],
    outliers: [{ metric_label: "المبلغ", observation_label: "صف 8", value: "100",
      lower: "-2.5", upper: "11.5", method: "IQR", interpretation: "خارج الحدود" }],
  },
  table: { columns: ["amount"], rows: [[10]], truncated: true },
};
describe("structured Arabic UI", () => {
  it("renders exact metrics, warnings, outlier bounds and chart without new downloads", () => {
    const html = renderToString(<AssistantMessage message={message}/>);
    for (const text of ["9007199254740993.12345", "غير معرّف", "تحذير اختبار",
      "نتيجة جزئية", "صفوف مقتطعة", "خارج الحدود", "11.5", "الإيرادات", "مساحة التحليل"]) {
      expect(html).toContain(text);
    }
    expect(html).not.toContain("تصدير CSV");
  });
  it("renders a structured report, preserving sections and locked export notice", () => {
    const html = renderToString(<AssistantMessage message={{
      ...message, report: { title: "تقرير حقيقي", summary: "ملخص",
        sections: [{ title: "المصادر", text: "مرجع فعلي" }],
        tables: [{ columns: ["دقة"], rows: [["9007199254740993.12345"]], truncated: false }],
        charts: [bar],
      },
    }}/>);
    expect(html).toContain("تقرير حقيقي");
    expect(html).toContain("مرجع فعلي");
    expect(html).toContain("9007199254740993.12345");
    expect(html).toContain("غير مفعّل");
    expect(html).not.toContain("تصدير CSV");
  });
  it("does not render evidence for a refused answer", () => {
    const html = renderToString(<AssistantMessage message={{ ...message, result_status: "refused" }}/>);
    expect(html).toContain("غير مسموح");
    expect(html).not.toContain("9007199254740993.12345");
    expect(html).not.toContain("الإيرادات");
  });
  it.each(["bar", "line", "histogram", "pie", "scatter"] as const)("renders %s", (type) => {
    const chart: ChartPayload = type === "scatter" ? {
      id: "scatter", type, title: "Plot", categories: [],
      series: [{ name: "pairs", points: [{ x: 2, y: 3 }, { x: 4, y: 6 }] }],
    } : { ...bar, type };
    const html = renderToString(<AnalyticsChart chart={chart}/>);
    expect(html).toContain('role="img"');
    expect(html).toContain("عرض بيانات الرسم");
    expect(html).not.toMatch(/NaN|Infinity/);
  });
  it("rejects malformed points and negative pie values", () => {
    expect(chartObservations({ ...bar, series: [{ name: "bad", values: [10] }] })).toBeNull();
    expect(chartObservations({ ...bar, type: "pie", series: [{ name: "bad", values: [-1, 2] }] })).toBeNull();
    expect(chartObservations({ ...bar, series: [{ name: "bad", values: [NaN, 2] }] })).toBeNull();
  });
  it("retains gaps, negative baselines and zero pie contributions", () => {
    const rows = chartObservations({ ...bar, type: "line", categories: ["a", "b", "c"],
      series: [{ name: "values", values: [1, null, 3] }] })!;
    expect(lineSegments(rows).map((segment) => segment.map((r) => r.index))).toEqual([[0], [2]]);
    expect(axisBounds([-4, 2], true)).toEqual([-4, 2]);
    expect(axisBounds([0], true)).toEqual([0, 1]);
    expect(axisBounds([0])).toEqual([-1, 1]);
    expect(pieFractions(chartObservations({ ...bar, type: "pie",
      series: [{ name: "values", values: [0, 2] }] })!)).toEqual([0, 1]);
  });
  it("escapes report and chart labels as text", () => {
    const html = renderToString(<AnalyticsChart chart={{ ...bar, title: "<script>bad</script>" }}/>);
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toContain("<script>bad</script>");
  });
});


describe("Arabic workspace landing", () => {
  it("renders real task starters, without fabricated KPI totals", () => {
    const html = renderToString(<AnalysisWelcome onSelect={() => {}}/>);
    for (const title of ["مقارنة البرامج", "التحليل المالي", "اللوائح والسياسات", "إعداد تقرير"]) {
      expect(html).toContain(title);
    }
    expect(html.match(/class="ba-workflow"/g)).toHaveLength(4);
    expect(html).toContain('dir="rtl"');
    expect(html).not.toContain("100000");
  });
});
