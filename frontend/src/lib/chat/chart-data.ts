import type { ChartPayload, ChartType } from "@/types";

export const CHART_NAMES: Record<ChartType, string> = {
  line: "خطي", bar: "أعمدة", pie: "دائري", scatter: "مبعثر", histogram: "مدرج تكراري",
};

const coordinate = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;

export interface ChartObservation {
  series: number;
  seriesName: string;
  index: number;
  label: string;
  x: number;
  y: number | null;
}

/** Validate the data-only payload rather than repairing invalid numbers. */
export function chartObservations(chart: ChartPayload): ChartObservation[] | null {
  if (!chart || !Object.prototype.hasOwnProperty.call(CHART_NAMES, chart.type)
    || typeof chart.title !== "string"
    || !Array.isArray(chart.series) || !chart.series.length || chart.series.length > 10) {
    return null;
  }
  const categories = chart.categories ?? [];
  if (!Array.isArray(categories) || categories.length > 200
    || categories.some((value) => typeof value !== "string")) return null;
  if (chart.type === "scatter" ? categories.length !== 0 : categories.length === 0) return null;
  if (chart.type === "pie" && chart.series.length !== 1) return null;
  const rows: ChartObservation[] = [];
  for (const [seriesIndex, series] of chart.series.entries()) {
    if (!series || typeof series.name !== "string") return null;
    if (chart.type === "scatter") {
      if (series.values != null || !Array.isArray(series.points) || !series.points.length
        || series.points.length > 200) return null;
      for (const [index, point] of series.points.entries()) {
        if (!point || !coordinate(point.x) || !coordinate(point.y)) return null;
        rows.push({ series: seriesIndex, seriesName: series.name, index,
          label: "النقطة " + (index + 1), x: point.x, y: point.y });
      }
    } else {
      if (series.points != null || !Array.isArray(series.values)
        || series.values.length !== categories.length) return null;
      for (const [index, value] of series.values.entries()) {
        if (value !== null && !coordinate(value)) return null;
        if (chart.type === "pie" && (value === null || value < 0)) return null;
        if (chart.type === "histogram" && (value === null || !Number.isInteger(value) || value < 0)) {
          return null;
        }
        rows.push({ series: seriesIndex, seriesName: series.name, index,
          label: categories[index], x: index, y: value });
      }
    }
  }
  if (!rows.some((row) => row.y !== null)) return null;
  if (chart.type === "pie" && !rows.some((row) => row.y !== null && row.y > 0)) return null;
  return rows;
}

export function axisBounds(values: number[], includeZero = false): [number, number] {
  let low = Math.min(...values);
  let high = Math.max(...values);
  if (includeZero) {
    low = Math.min(low, 0);
    high = Math.max(high, 0);
  }
  if (low === high) {
    if (low === 0) return includeZero ? [0, 1] : [-1, 1];
    const padding = Math.max(Math.abs(low) * 0.05, Number.MIN_VALUE);
    low -= padding;
    high += padding;
  }
  return [low, high];
}

/** Break paths on null observations. */
export function lineSegments(rows: ChartObservation[]): ChartObservation[][] {
  const segments: ChartObservation[][] = [];
  let current: ChartObservation[] = [];
  for (const row of rows) {
    if (row.y === null) {
      if (current.length) segments.push(current);
      current = [];
    } else {
      current.push(row);
    }
  }
  if (current.length) segments.push(current);
  return segments;
}

export function pieFractions(rows: ChartObservation[]): number[] {
  const total = rows.reduce((sum, row) => sum + (row.y ?? 0), 0);
  return total > 0 ? rows.map((row) => (row.y ?? 0) / total) : [];
}
