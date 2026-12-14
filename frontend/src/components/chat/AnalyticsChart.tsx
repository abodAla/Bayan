"use client";

import React, { useState } from "react";
import { ChartNoAxesCombined, List, ChartPie } from "lucide-react";
import type { ChartPayload } from "@/types";
import {
  axisBounds, chartObservations, CHART_NAMES, lineSegments, pieFractions,
  type ChartObservation,
} from "@/lib/chat/chart-data";

const PALETTE = ["#007681", "#2664a6", "#b45309", "#7856a5", "#16805d", "#b94e63",
  "#49627d", "#916125", "#477ea3", "#6561ad", "#98653d", "#687b34"];
const color = (index: number) => PALETTE[index % PALETTE.length];
const tick = (number: number) => String(Number(number.toPrecision(4)));
const exact = (value: number | null) => value === null ? "غير متاح" : String(value);
const short = (label: string) => label.length > 12 ? label.slice(0, 11) + "…" : label;

function Cartesian({ chart, rows, active, select }: {
  chart: ChartPayload; rows: ChartObservation[]; active: number; select: (index: number) => void;
}) {
  const scatter = chart.type === "scatter";
  const bars = chart.type === "bar" || chart.type === "histogram";
  const categories = chart.categories ?? [];
  const n = categories.length;
  const seriesCount = chart.series.length;
  const width = scatter ? 560 : Math.max(560, n * Math.max(54, bars ? 13 * seriesCount : 54) + 112);
  const height = 278;
  const left = 86, right = width - 22, top = 18, bottom = 220;
  const plotWidth = right - left;
  const [yMin, yMax] = axisBounds(rows.flatMap((r) => r.y === null ? [] : [r.y]), bars);
  const [xMin, xMax] = scatter ? axisBounds(rows.map((r) => r.x)) : [0, Math.max(1, n)];
  const y = (value: number) => bottom - (value - yMin) / (yMax - yMin) * (bottom - top);
  const x = (value: number) => scatter
    ? left + (value - xMin) / (xMax - xMin) * plotWidth
    : left + (value + 0.5) / Math.max(1, n) * plotWidth;
  const baseline = bars ? y(0) : bottom;
  const band = plotWidth / Math.max(1, n);
  const barWidth = band * (chart.type === "histogram" ? 1 : 0.76) / seriesCount;

  return (
    <div className="ba-plot-scroll" tabIndex={0} aria-label="منطقة الرسم القابلة للتمرير">
      <svg className="ba-plot" width={width} height={height}
        viewBox={"0 0 " + width + " " + height} role="img" aria-label={chart.title} direction="ltr">
        <title>{chart.title}</title>
        {Array.from({ length: 5 }, (_, i) => {
          const value = yMin + (yMax - yMin) * (i / 4);
          const yy = y(value);
          return <g key={i}>
            <line className="ba-gridline" x1={left} x2={right} y1={yy} y2={yy} />
            <text className="ba-tick" x={left - 8} y={yy + 4} textAnchor="end">{tick(value)}</text>
          </g>;
        })}
        <line className="ba-axis" x1={left} x2={right} y1={baseline} y2={baseline} />
        {scatter ? Array.from({ length: 5 }, (_, i) => {
          const value = xMin + (xMax - xMin) * (i / 4);
          return <text className="ba-tick" key={i} x={x(value)} y={bottom + 20}
            textAnchor="middle">{tick(value)}</text>;
        }) : categories.map((label, index) => (
          <text key={index} className="ba-tick" x={x(index)} y={bottom + 19}
            textAnchor="middle"><title>{label}</title>{short(label)}</text>
        ))}
        {chart.type === "line" && chart.series.map((_, seriesIndex) => (
          <g key={seriesIndex}>
            {lineSegments(rows.filter((row) => row.series === seriesIndex)).map((segment, i) =>
              <polyline key={i}
                points={segment.map((row) => x(row.x) + "," + y(row.y!)).join(" ")}
                stroke={color(seriesIndex)} strokeWidth="2.4" strokeLinejoin="round"
                strokeLinecap="round" fill="none" vectorEffect="non-scaling-stroke" />
            )}
          </g>
        ))}
        {rows.map((row, index) => {
          if (row.y === null) return null;
          const xx = x(row.x), yy = y(row.y);
          const selected = index === active;
          const title = row.seriesName + " · " + row.label + ": " + exact(row.y);
          return <g key={index} onMouseEnter={() => select(index)} onClick={() => select(index)}
            className="ba-mark">
            <title>{title}</title>
            {bars ? <rect x={xx - barWidth * seriesCount / 2 + row.series * barWidth}
              y={Math.min(yy, baseline)} width={Math.max(0, barWidth - (chart.type === "histogram" ? 0.8 : 2))}
              height={Math.abs(baseline - yy)} rx={chart.type === "histogram" ? 0 : 2}
              fill={color(row.series)} opacity={selected ? 1 : 0.78}
              stroke={selected ? "#0a2342" : "none"} />
              : <circle cx={xx} cy={yy} r={selected ? 6 : scatter ? 4 : 3.5}
                fill={color(row.series)} stroke="white" strokeWidth={selected ? 2 : 1} />}
          </g>;
        })}
      </svg>
    </div>
  );
}

function Pie({ rows, active, select }: {
  rows: ChartObservation[]; active: number; select: (index: number) => void;
}) {
  const fractions = pieFractions(rows);
  let offset = 0;
  return <div className="ba-pie-layout">
    <svg className="ba-donut" viewBox="0 0 220 220" role="img" aria-label="توزيع القيم المسترجعة">
      <circle cx="110" cy="110" r="78" fill="none" stroke="#e9eef3" strokeWidth="38"/>
      {rows.map((row, index) => {
        const fraction = fractions[index];
        const start = offset;
        offset += fraction;
        if (!fraction) return null;
        return <circle key={index} cx="110" cy="110" r="78" fill="none"
          transform="rotate(-90 110 110)" stroke={color(index)}
          strokeWidth={active === index ? 43 : 38} pathLength={1}
          strokeDasharray={fraction + " " + (1 - fraction)} strokeDashoffset={-start}
          onMouseEnter={() => select(index)} onClick={() => select(index)} className="ba-mark">
          <title>{row.label + ": " + exact(row.y)}</title>
        </circle>;
      })}
      <text x="110" y="105" textAnchor="middle" className="ba-pie-center">الحصة</text>
      <text x="110" y="132" textAnchor="middle" className="ba-pie-value">
        {(fractions[active] * 100).toFixed(1)}%
      </text>
    </svg>
    <div className="ba-pie-legend">
      {rows.map((row, index) => (
        <button key={index} type="button" className="ba-legend-row"
          aria-pressed={active === index} onClick={() => select(index)}>
          <span className="ba-swatch" style={{ background: color(index) }} />
          <span>{row.label}</span>
          <bdi dir="ltr">{(fractions[index] * 100).toFixed(1)}%</bdi>
        </button>
      ))}
      <small>النسب تقريبية لأغراض العرض، من مجموع القيم المسترجعة.</small>
    </div>
  </div>;
}

export function AnalyticsChart({ chart }: { chart: ChartPayload }) {
  const [activeIndex, setActive] = useState(0);
  const [showTable, setShowTable] = useState(false);
  const rows = chartObservations(chart);
  if (!rows) return <p className="ba-notice" role="status">تعذر عرض رسم غير مطابق لعقد البيانات.</p>;
  const active = Math.min(activeIndex, rows.length - 1);
  const selected = rows[active];
  return (
    <figure className="ba-chart" aria-label={chart.title}>
      <header className="ba-chart-header">
        <div>
          <span className="ba-eyebrow">{CHART_NAMES[chart.type]}</span>
          <h4>{chart.title}</h4>
          <p>{[chart.x_label, chart.y_label, chart.unit].filter(Boolean).join(" · ")}</p>
        </div>
        <div className="ba-view-toggle" role="group" aria-label="طريقة عرض الرسم">
          <button type="button" aria-pressed={!showTable} onClick={() => setShowTable(false)}
            aria-label="عرض الرسم">
            {chart.type === "pie" ? <ChartPie size={15} /> : <ChartNoAxesCombined size={15} />}
            رسم
          </button>
          <button type="button" aria-pressed={showTable} onClick={() => setShowTable(true)}
            aria-label="عرض بيانات الرسم"><List size={15}/> بيانات</button>
        </div>
      </header>
      {showTable ? <div className="ba-data-scroll" tabIndex={0} aria-label="بيانات الرسم">
        <table className="ba-data-table">
          <thead><tr><th scope="col">السلسلة</th>
            <th scope="col">{chart.x_label || "الفئة / س"}</th>
            <th scope="col">{chart.y_label || "القيمة / ص"}</th></tr></thead>
          <tbody>{rows.map((row, index) => <tr key={index}>
            <td>{row.seriesName}</td>
            <td>{chart.type === "scatter" ? <bdi dir="ltr">{row.x}</bdi> : row.label}</td>
            <td><bdi dir="ltr">{exact(row.y)}</bdi></td>
          </tr>)}</tbody>
        </table>
      </div> : <>
        {chart.type === "pie" ? <Pie rows={rows} active={active} select={setActive} />
          : <Cartesian chart={chart} rows={rows} active={active} select={setActive}/>}
        {chart.type !== "pie" && <div className="ba-series-legend">
          {chart.series.map((series, index) => <span key={index}>
            <span className="ba-swatch" style={{ background: color(index) }}/>{series.name}
          </span>)}
        </div>}
        <div className="ba-inspector">
          <label>فحص نقطة
            <select value={active} onChange={(event) => setActive(Number(event.target.value))}>
              {rows.map((row, index) => <option key={index} value={index}>
                {row.label} · {row.seriesName}
              </option>)}
            </select>
          </label>
          <div className="ba-inspector-value">
            {chart.type === "scatter" && <span>س: <bdi dir="ltr">{selected.x}</bdi> · </span>}
            <strong><bdi dir="ltr">{exact(selected.y)}</bdi></strong>
            {chart.unit && <small>{chart.unit}</small>}
          </div>
        </div>
      </>}
      <figcaption>بيانات الرسم كما وردت من الخادم · المؤشرات العشرية هي المرجع الدقيق.</figcaption>
    </figure>
  );
}
