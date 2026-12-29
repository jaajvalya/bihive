// Builds chart settings from a query result. Used by the screen and by PDF export.
import type { EChartsCoreOption } from "echarts/core";

import { formatCell, formatValue, MONTHS, periodText, UNIT_NAMES } from "../lib/format";
import type { Column, Plan, Result, Row } from "../lib/types";

export const SERIES = ["#1462D9", "#0B3A75", "#5B9BEF", "#00838F", "#7A5AC8", "#8FA9CF", "#B26A00", "#4E6E8E"];
export const PALE = "#BAD3F7";
const TEXT = "#5B6B82";
const LINE = "#E3EAF4";
const FONT = "Arial, Helvetica, sans-serif";

export interface Mark {
  term: string;
  label: string;
  value: string;
}

export interface Pivot {
  categories: (string | number | null)[];
  series: string[];
  value: (category: unknown, series: string) => number | null;
}

export function split(result: Result) {
  const dims = result.columns.filter((c) => c.role !== "measure");
  const measures = result.columns.filter((c) => c.role === "measure");
  return { dims, measures };
}

/** Categories and series. The second breakdown becomes the series, otherwise each measure is one. */
export function pivot(result: Result): Pivot {
  const { dims, measures } = split(result);
  const categories = new Set<string | number | null>();
  const series = new Set<string>();
  const cells = new Map<string, number | null>();
  const key = (category: unknown, name: string) => `${category}\u0000${name}`;
  for (const row of result.rows) {
    const category = dims[0] ? row[dims[0].key] : "";
    categories.add(category);
    if (dims.length > 1) {
      const name = String(row[dims[1].key] ?? "Not set");
      series.add(name);
      cells.set(key(category, name), row[measures[0].key] as number | null);
    } else {
      for (const m of measures) {
        series.add(m.label);
        cells.set(key(category, m.label), row[m.key] as number | null);
      }
    }
  }
  const sorted = dims.length > 1 && dims[1].role !== "time" ? [...series].sort() : [...series];
  return { categories: [...categories], series: sorted, value: (category, name) => cells.get(key(category, name)) ?? null };
}

function shortDate(value: unknown, column: Column, index: number): string {
  const text = String(value ?? "");
  const month = Number(text.slice(5, 7)) - 1;
  const year = text.slice(0, 4);
  if (column.grain === "month") return index === 0 || month === 0 ? `${MONTHS[month]}\n${year}` : MONTHS[month];
  if (column.grain === "year") return year;
  if (column.grain === "quarter") return `${MONTHS[month]}\n${year}`;
  return `${Number(text.slice(8, 10))} ${MONTHS[month]}`;
}

function axisValue(unit: string, currency: string) {
  return (value: number) => {
    if (unit === "percent") return `${+(value * 100).toFixed(2)}%`;
    if (unit === "ratio") return String(+value.toFixed(4));
    if (unit === "currency") return formatValue(value, unit, currency).replace(/\.0+(?=[MB]$)/, "").replace(/(\.\d)0(?=[MB]$)/, "$1");
    return Math.abs(value) >= 1e6 ? `${+(value / 1e6).toFixed(1)}M` : Math.abs(value) >= 1e4 ? `${+(value / 1e3).toFixed(1)}K` : String(+value.toFixed(2));
  };
}

const escape = (text: string) => text.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

export interface ChartContext {
  currency: string;
  /** Value of the first breakdown that the page is filtered by, shown in full colour. */
  selected?: string[];
  print?: boolean;
}

/** One line under the title: unit, grain and measure. */
export function subtitle(result: Result, plan?: Plan | null): string {
  const { dims, measures } = split(result);
  const unit = measures[0]?.unit;
  const grain = dims.find((d) => d.role === "time")?.grain;
  const rhythm: Record<string, string> = { day: "daily", week: "weekly", month: "monthly", quarter: "quarterly", year: "yearly" };
  const words = [unit ? UNIT_NAMES[unit] ?? unit : "", grain ? rhythm[grain] : ""].filter(Boolean);
  const period = plan?.period ? periodText(plan.period).toLowerCase() : "";
  return [words.join(", "), period].filter(Boolean).join(". ").replace(/\. (\w)/, (_, c: string) => `. ${c.toUpperCase()}`);
}

/** Says when the last point covers a period that has not finished yet. */
export function openPeriod(result: Result): string {
  const time = result.columns.find((c) => c.role === "time");
  const last = result.rows.at(-1)?.[time?.key ?? ""];
  if (!time || !last || time.grain === "day" || time.grain === "week") return "";
  const today = new Date().toISOString();
  const start = new Date(String(last));
  const months = { month: 1, quarter: 3, year: 12 }[time.grain ?? "month"] ?? 1;
  const end = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + months, 1)).toISOString();
  return String(last) <= today && today < end ? `${formatCell(last, time)} is not complete yet` : "";
}

export function describe(title: string, chart: string, result: Result, currency: string): string {
  const { dims, measures } = split(result);
  if (!result.rows.length || !measures.length) return `${title}. No data.`;
  const m = measures[0];
  const label = (row: Row) => dims.map((d) => formatCell(row[d.key], d)).join(", ");
  const rows = result.rows.filter((r) => r[m.key] !== null);
  if (!rows.length) return `${title}. No values.`;
  const high = rows.reduce((a, b) => ((b[m.key] as number) > (a[m.key] as number) ? b : a));
  const low = rows.reduce((a, b) => ((b[m.key] as number) < (a[m.key] as number) ? b : a));
  return `${title}. ${chart.replace("_", " ")} chart with ${rows.length} values. Highest ${formatCell(high[m.key], m, currency)} for ${label(high)}. Lowest ${formatCell(low[m.key], m, currency)} for ${label(low)}.`;
}

export function chartOption(chart: string, result: Result, context: ChartContext): EChartsCoreOption {
  const { dims, measures } = split(result);
  const { currency } = context;
  const unit = measures[0]?.unit ?? "";
  const base = {
    animation: !context.print, animationDuration: 300, textStyle: { fontFamily: FONT, fontSize: 12, color: TEXT },
    aria: { enabled: false }, color: SERIES,
  };
  if (chart === "heatmap") return { ...base, ...heatmap(result, context) };
  if (chart === "scatter") return { ...base, ...scatter(result, context) };

  const data = pivot(result);
  const time = dims[0]?.role === "time" ? dims[0] : null;
  const bars = chart === "bar" || chart === "stacked_bar";
  // Long names read better on horizontal bars.
  const flat = bars && !time && (data.categories.length > 7 || data.categories.some((c) => String(c).length > 14));
  const many = data.series.length > 1;
  const labels = data.categories.map((c, i) => (time ? shortDate(c, time, i) : String(c ?? "Not set")));
  const limits = !many && result.target ? result.target : null;
  const values = data.series.flatMap((s) => data.categories.map((c) => data.value(c, s))).filter((v): v is number => v !== null);
  const low = Math.min(...values, limits?.target ?? Infinity);
  const high = Math.max(...values, limits?.target ?? -Infinity);
  const zero = bars || chart === "area" || low < 0;
  const pad = (high - low || Math.abs(high) || 1) * 0.15;
  const top = !many && bars ? Math.max(...values) : null;

  const series = data.series.map((name, index) => {
    const points = data.categories.map((c, i) => {
      const value = data.value(c, name);
      if (!bars || many) {
        const last = i === data.categories.length - 1;
        return !many && !bars && last ? { value, symbol: "circle", symbolSize: 8 } : value;
      }
      const chosen = context.selected?.length ? context.selected.includes(String(c)) : !time && value === top;
      return { value, itemStyle: { color: time || chosen ? SERIES[0] : PALE } };
    });
    return {
      name, type: bars ? "bar" : "line", data: flat ? [...points].reverse() : points,
      ...(bars
        ? { stack: chart === "stacked_bar" ? "all" : undefined, barMaxWidth: 44, barMinHeight: 1, itemStyle: { borderRadius: chart === "stacked_bar" ? 0 : flat ? [0, 3, 3, 0] : [3, 3, 0, 0] } }
        : { symbol: many || data.categories.length > 40 ? "none" : "circle", symbolSize: data.categories.length === 1 ? 8 : 1, showSymbol: true, lineStyle: { width: 2.5 }, connectNulls: false, emphasis: { focus: "series" } }),
      ...(chart === "area" ? { stack: many ? "all" : undefined, areaStyle: { opacity: many ? 0.55 : 0.16 } } : {}),
      label: { show: bars && !many && data.categories.length <= 14, position: flat ? "right" : "top", color: "#1B2A41", fontSize: 12, formatter: (p: { value: number | null }) => (p.value === null ? "" : formatValue(p.value, unit, currency)) },
      ...(limits && index === 0
        ? {
            markLine: {
              silent: true, symbol: "none", lineStyle: { type: "dashed", color: TEXT, width: 1.5 },
              label: { formatter: `Target ${axisValue(unit, currency)(limits.target)}`, position: flat ? "end" : "insideEndTop", color: TEXT, fontSize: 11 },
              data: [flat ? { xAxis: limits.target } : { yAxis: limits.target }],
            },
          }
        : {}),
    };
  });

  const category = {
    type: "category", data: flat ? [...labels].reverse() : labels, axisTick: { show: false }, axisLine: { lineStyle: { color: "#C6D2E3" } },
    axisLabel: { color: TEXT, fontSize: 11, hideOverlap: true, ...(flat ? { width: 130, overflow: "truncate" } : {}) }, boundaryGap: bars || data.categories.length === 1,
  };
  const measure = {
    type: "value", min: zero ? undefined : Math.max(0, low - pad), max: zero ? undefined : high + pad, splitNumber: 4,
    axisLabel: { color: TEXT, fontSize: 11, formatter: axisValue(unit, currency), showMinLabel: zero, showMaxLabel: zero }, splitLine: { lineStyle: { color: LINE } },
    show: !(bars && !many && data.categories.length <= 14),
  };
  return {
    ...base,
    grid: { left: 8, right: flat ? 64 : 18, top: many ? 34 : 22, bottom: 4, containLabel: true },
    legend: many ? { top: 0, left: 0, icon: "roundRect", itemWidth: 12, itemHeight: 8, textStyle: { color: "#1B2A41", fontSize: 12 }, type: "scroll" } : undefined,
    tooltip: {
      trigger: "axis", axisPointer: { type: bars ? "shadow" : "line" }, confine: true, borderColor: LINE, textStyle: { color: "#1B2A41", fontSize: 12 },
      formatter: (items: { dataIndex: number; seriesName: string; value: number | null; color: string }[]) => {
        const position = flat ? data.categories.length - 1 - items[0].dataIndex : items[0].dataIndex;
        const head = dims[0] ? formatCell(data.categories[position], dims[0]) : "";
        const lines = items.filter((i) => i.value !== null && i.value !== undefined).map((i) => {
          const m = dims.length > 1 ? measures[0] : measures.find((c) => c.label === i.seriesName) ?? measures[0];
          return `<div style="display:flex;gap:16px;justify-content:space-between"><span>${escape(i.seriesName)}</span><strong>${escape(formatValue(i.value, m.unit, currency))}</strong></div>`;
        });
        return `<div style="margin-bottom:4px;color:${TEXT}">${escape(head)}</div>${lines.join("")}`;
      },
    },
    xAxis: flat ? measure : category,
    yAxis: flat ? category : measure,
    series,
  };
}

function heatmap(result: Result, { currency }: ChartContext): EChartsCoreOption {
  const { dims, measures } = split(result);
  const [x, y] = dims[0]?.role === "time" ? [dims[0], dims[1]] : [dims[1], dims[0]];
  const m = measures[0];
  const list = (d: Column) => [...new Set(result.rows.map((r) => r[d.key]))].sort((a, b) => String(a).localeCompare(String(b)));
  const [across, down] = [list(x), list(y).reverse()];
  const cells = result.rows.map((r) => [across.indexOf(r[x.key]), down.indexOf(r[y.key]), r[m.key]]);
  const values = result.rows.map((r) => r[m.key]).filter((v): v is number => typeof v === "number");
  const middle = (Math.min(...values) + Math.max(...values)) / 2;
  return {
    grid: { left: 8, right: 8, top: 8, bottom: 4, containLabel: true },
    tooltip: { confine: true, borderColor: LINE, textStyle: { color: "#1B2A41", fontSize: 12 }, formatter: (p: { value: [number, number, number | null] }) => `${escape(formatCell(down[p.value[1]], y))}, ${escape(formatCell(across[p.value[0]], x))}<br><strong>${escape(formatCell(p.value[2], m, currency))}</strong>` },
    xAxis: { type: "category", data: across.map((v, i) => (x.role === "time" ? shortDate(v, x, i) : String(v ?? "Not set"))), axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: TEXT, fontSize: 11 } },
    yAxis: { type: "category", data: down.map((v) => String(v ?? "Not set")), axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: TEXT, fontSize: 11 } },
    visualMap: { show: false, min: Math.min(...values), max: Math.max(...values), inRange: { color: ["#E8F1FC", "#8FB8F0", "#1462D9"] } },
    series: [{
      type: "heatmap", itemStyle: { borderColor: "#fff", borderWidth: 3, borderRadius: 4 },
      data: cells.map((c) => ({ value: c, label: { color: (c[2] as number) > middle + (Math.max(...values) - middle) * 0.35 ? "#FFFFFF" : "#0B3A75" } })),
      label: { show: across.length <= 12, fontSize: 11, formatter: (p: { value: [number, number, number | null] }) => formatValue(p.value[2], m.unit, currency) },
    }],
  };
}

function scatter(result: Result, { currency }: ChartContext): EChartsCoreOption {
  const { dims, measures } = split(result);
  const [x, y] = [measures[0], measures[1] ?? measures[0]];
  const name = (row: Row) => dims.map((d) => formatCell(row[d.key], d)).join(", ");
  const axis = (m: Column) => ({
    type: "value", name: m.label, nameLocation: "middle", nameGap: 30, scale: true, splitLine: { lineStyle: { color: LINE } }, axisLine: { show: false },
    nameTextStyle: { color: TEXT, fontSize: 11 }, axisLabel: { color: TEXT, fontSize: 11, formatter: axisValue(m.unit ?? "", currency) },
  });
  return {
    grid: { left: 34, right: 24, top: 18, bottom: 34, containLabel: true },
    tooltip: { confine: true, borderColor: LINE, textStyle: { color: "#1B2A41", fontSize: 12 }, formatter: (p: { data: { name: string; value: number[] } }) => `${escape(p.data.name)}<br>${escape(x.label)}: <strong>${escape(formatValue(p.data.value[0], x.unit, currency))}</strong><br>${escape(y.label)}: <strong>${escape(formatValue(p.data.value[1], y.unit, currency))}</strong>` },
    xAxis: axis(x), yAxis: { ...axis(y), nameGap: 46 },
    series: [{
      type: "scatter", symbolSize: 12, itemStyle: { color: SERIES[0], opacity: 0.75 },
      data: result.rows.filter((r) => r[x.key] !== null && r[y.key] !== null).map((r) => ({ name: name(r), value: [r[x.key], r[y.key]] })),
      label: { show: result.rows.length <= 12, position: "top", color: "#1B2A41", fontSize: 11, formatter: "{b}" },
    }],
  };
}

/** The breakdown value behind a clicked mark, if it can be used as a filter. */
export function markFor(result: Result, event: { dataIndex: number; seriesName?: string; name?: string; value?: unknown }, chart: string): Mark | null {
  const { dims } = split(result);
  const data = pivot(result);
  const pick = (d: Column | undefined, value: unknown) => (d && d.role === "dimension" && value !== null && value !== undefined ? { term: d.key, label: d.label, value: String(value) } : null);
  if (chart === "scatter") return pick(dims.find((d) => d.role === "dimension"), result.rows[event.dataIndex]?.[dims.find((d) => d.role === "dimension")?.key ?? ""]);
  if (chart === "heatmap") {
    const y = dims[0]?.role === "time" ? dims[1] : dims[0];
    const down = [...new Set(result.rows.map((r) => r[y.key]))].sort((a, b) => String(a).localeCompare(String(b))).reverse();
    return pick(y, down[(event.value as number[])[1]]);
  }
  if (dims[0]?.role === "dimension") {
    const names = data.categories.map((c) => String(c ?? "Not set"));
    return pick(dims[0], event.name !== undefined && names.includes(event.name) ? event.name : null);
  }
  return dims[1] ? pick(dims[1], event.seriesName) : null;
}
