import { useMemo, useState } from "react";

import { Chart } from "../charts/Chart";
import type { Mark } from "../charts/options";
import { query } from "../lib/api";
import { formatValue } from "../lib/format";
import { useLoad, useMe } from "../lib/hooks";
import type { Column, Result, Row } from "../lib/types";
import { Empty, Field, Loaded, Select } from "../ui/ui";

type Measure = "tokens" | "tokens_in" | "tokens_out" | "calls" | "cost_usd";
type Slice = "feature" | "model" | "person" | "outcome";

interface Point {
  period: string;
  series: string;
  calls: number;
  tokens_in: number;
  tokens_out: number;
  tokens: number;
  cost_usd: number;
}

interface Usage {
  grain: string;
  slice: Slice;
  options: { features: string[]; models: string[]; people: string[]; outcomes: string[] };
  totals: Record<Measure | "calls", number>;
  previous: Record<Measure | "calls", number>;
  trend: Point[];
  breakdown: ({ name: string } & Record<Measure | "calls", number>)[];
}

const FEATURES: Record<string, string> = {
  aura: "Ask Aura", insights: "Insights", recommendations: "Recommendations", instructions: "Instructions",
  adhoc: "Ad hoc reports", definitions: "Glossary suggestions",
};
const MEASURES: [Measure, string][] = [
  ["tokens", "Total tokens"], ["tokens_in", "Tokens in"], ["tokens_out", "Tokens out"], ["calls", "Calls"], ["cost_usd", "Cost"],
];
const SLICES: [Slice, string][] = [["feature", "Feature"], ["model", "Model"], ["person", "Person"], ["outcome", "Result"]];

function label(slice: Slice, value: string) {
  return slice === "feature" ? FEATURES[value] ?? value : value;
}

function change(now: number, before: number) {
  if (!before) return now ? "No earlier use in the previous period" : "No change from the previous period";
  const percent = Math.round(((now - before) / before) * 100);
  return `${percent > 0 ? "+" : ""}${percent}% versus the previous period`;
}

function shown(measure: Measure, value: number, currency: string) {
  if (measure === "cost_usd") return `${currency === "USD" ? "$" : `${currency} `}${value.toFixed(2)}`;
  return formatValue(value, "number", currency);
}

function chartResult(rows: Row[], columns: Column[]): Result {
  return {
    columns, rows,
    meta: {
      source: "AI call log", dataset: "Token usage", dataset_id: "", dataset_path: "", sensitivity: "internal",
      as_of: null, period: null, definitions: [], excluded_filters: [], truncated: false, row_limit: rows.length,
      query: { language: "", text: "" }, row_rules: [], cached: false, stale: false,
    },
  };
}

export function TokenUsage() {
  const me = useMe();
  const [period, setPeriod] = useState("30");
  const [grain, setGrain] = useState("day");
  const [slice, setSlice] = useState<Slice>("feature");
  const [measure, setMeasure] = useState<Measure>("tokens");
  const [feature, setFeature] = useState("");
  const [model, setModel] = useState("");
  const [person, setPerson] = useState("");
  const [outcome, setOutcome] = useState("");
  const path = `/token-usage${query({ period, grain, slice, feature, model, person, outcome })}`;
  const usage = useLoad<Usage>(["token-usage", period, grain, slice, feature, model, person, outcome], path);
  const unit = measure === "cost_usd" ? "currency" : "number";
  const trend = useMemo(() => {
    const rows = (usage.data?.trend ?? []).map((point) => ({ period: point.period, series: label(slice, point.series), value: point[measure] }));
    return chartResult(rows, [
      { key: "period", label: "Period", role: "time", type: "date", grain },
      { key: "series", label: SLICES.find(([id]) => id === slice)?.[1] ?? "Slice", role: "dimension", type: "string" },
      { key: "value", label: MEASURES.find(([id]) => id === measure)?.[1] ?? "Tokens", role: "measure", type: "number", unit },
    ]);
  }, [usage.data, grain, slice, measure, unit]);
  const bars = useMemo(() => {
    const rows = (usage.data?.breakdown ?? []).map((point) => ({ name: label(slice, point.name), value: point[measure] }));
    return chartResult(rows, [
      { key: "name", label: SLICES.find(([id]) => id === slice)?.[1] ?? "Slice", role: "dimension", type: "string" },
      { key: "value", label: MEASURES.find(([id]) => id === measure)?.[1] ?? "Tokens", role: "measure", type: "number", unit },
    ]);
  }, [usage.data, slice, measure, unit]);
  const pick = (mark: Mark | null) => {
    if (!mark) return;
    const raw = slice === "feature" ? Object.entries(FEATURES).find(([, name]) => name === mark.value)?.[0] ?? mark.value : mark.value;
    if (slice === "feature") setFeature(raw);
    if (slice === "model") setModel(raw);
    if (slice === "person") setPerson(raw);
    if (slice === "outcome") setOutcome(raw);
  };
  const clear = () => { setFeature(""); setModel(""); setPerson(""); setOutcome(""); };
  const filtered = Boolean(feature || model || person || outcome);
  return (
    <section className="stack" style={{ marginTop: 16 }}>
      <div className="row between">
        <div>
          <h2>Token utilization</h2>
          <p className="muted small">Model tokens from the AI call log. Built-in rules do not use tokens.{me.sample_data ? " This workspace includes sample model usage so the trend can be read." : ""}</p>
        </div>
        {filtered && <button type="button" className="btn small" onClick={clear}>Clear filters</button>}
      </div>
      <div className="card filters">
        <Field label="Period"><Select value={period} onChange={setPeriod} options={[{ value: "7", label: "Last 7 days" }, { value: "30", label: "Last 30 days" }, { value: "90", label: "Last 90 days" }, { value: "month", label: "This month" }]} /></Field>
        <Field label="Grain"><Select value={grain} onChange={setGrain} options={[{ value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} /></Field>
        <Field label="Slice by"><Select value={slice} onChange={(value) => setSlice(value as Slice)} options={SLICES.map(([value, name]) => ({ value, label: name }))} /></Field>
        <Field label="Measure"><Select value={measure} onChange={(value) => setMeasure(value as Measure)} options={MEASURES.map(([value, name]) => ({ value, label: name }))} /></Field>
        <Field label="Feature"><Select value={feature} onChange={setFeature} empty="All features" options={(usage.data?.options.features ?? []).map((value) => ({ value, label: label("feature", value) }))} /></Field>
        <Field label="Model"><Select value={model} onChange={setModel} empty="All models" options={(usage.data?.options.models ?? []).map((value) => ({ value, label: value }))} /></Field>
        <Field label="Person"><Select value={person} onChange={setPerson} empty="Everyone" options={(usage.data?.options.people ?? []).map((value) => ({ value, label: value }))} /></Field>
        <Field label="Result"><Select value={outcome} onChange={setOutcome} empty="Any result" options={(usage.data?.options.outcomes ?? []).map((value) => ({ value, label: value }))} /></Field>
      </div>
      <Loaded request={usage} height={280}>
        {(data) => data.totals.calls ? (
          <div className="stack">
            <div className="token-kpis">
              {MEASURES.filter(([id]) => id !== "tokens_in" && id !== "tokens_out").map(([id, name]) => (
                <section key={id} className="card kpi">
                  <span className="muted small">{name}</span>
                  <span className="kpi-value">{shown(id, data.totals[id], me.rules.currency)}</span>
                  <span className="kpi-change">{change(data.totals[id], data.previous[id])}</span>
                </section>
              ))}
              <section className="card kpi">
                <span className="muted small">Tokens in / out</span>
                <span className="kpi-value">{shown("tokens", data.totals.tokens_in, me.rules.currency)} / {shown("tokens", data.totals.tokens_out, me.rules.currency)}</span>
                <span className="kpi-change">Input and output tokens in this slice</span>
              </section>
            </div>
            <div className="token-charts">
              <section className="card">
                <h2>Trend</h2>
                <p className="muted small">Click a line to keep that {SLICES.find(([id]) => id === slice)?.[1].toLowerCase()}.</p>
                <Chart chart="line" title="Token trend" result={trend} context={{ currency: me.rules.currency }} height={260} onPick={pick} />
              </section>
              <section className="card">
                <h2>By {SLICES.find(([id]) => id === slice)?.[1].toLowerCase()}</h2>
                <p className="muted small">Click a bar to filter the dashboard.</p>
                <Chart chart="bar" title="Token breakdown" result={bars} context={{ currency: me.rules.currency }} height={260} onPick={pick} />
              </section>
            </div>
            <section className="card scroll" style={{ padding: 0 }}>
              <table className="data">
                <thead><tr><th>{SLICES.find(([id]) => id === slice)?.[1]}</th><th className="num">Calls</th><th className="num">Tokens in</th><th className="num">Tokens out</th><th className="num">Total tokens</th><th className="num">Cost</th></tr></thead>
                <tbody>{data.breakdown.map((row) => (
                  <tr key={row.name}>
                    <th scope="row"><button type="button" className="cell-button" onClick={() => pick({ term: slice, label: slice, value: label(slice, row.name) })}>{label(slice, row.name)}</button></th>
                    <td className="num">{formatValue(row.calls)}</td>
                    <td className="num">{formatValue(row.tokens_in)}</td>
                    <td className="num">{formatValue(row.tokens_out)}</td>
                    <td className="num">{formatValue(row.tokens)}</td>
                    <td className="num">{shown("cost_usd", row.cost_usd, me.rules.currency)}</td>
                  </tr>
                ))}</tbody>
              </table>
            </section>
          </div>
        ) : <Empty title="No AI calls in this period">Change the period or clear the filters.</Empty>}
      </Loaded>
    </section>
  );
}
