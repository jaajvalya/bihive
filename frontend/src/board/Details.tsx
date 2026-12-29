// How a number is made: formula, sources, filters, refresh time, query and up to 1,000 rows.
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../lib/api";
import { formatCell, formatDate, periodText, when } from "../lib/format";
import type { Column, Plan, Result, Row } from "../lib/types";
import { Dialog, Loaded, Tabs } from "../ui/ui";

interface RawRows {
  columns: { key: string; label: string; type: string; masked: boolean }[];
  rows: Row[];
  truncated: boolean;
  limit: number;
}

export function Details({ title, plan, result, currency, onClose }: { title: string; plan: Plan; result: Result; currency: string; onClose: () => void }) {
  const [tab, setTab] = useState("definition");
  const { meta } = result;
  const names = new Map(result.columns.map((c) => [c.key, c.label]));
  const filters = (plan.filters ?? []).filter((f) => !meta.excluded_filters.some((e) => e.term === f.term));
  return (
    <Dialog title={title} onClose={onClose} size="wide">
      <Tabs label="Details" value={tab} onChange={setTab} tabs={[["definition", "Definition"], ["rows", "Underlying rows"], ["query", "Query"]]} />
      {tab === "definition" && (
        <div className="stack">
          {meta.definitions.map((d) => (
            <div key={d.slug} className="stack tight">
              <h3>{d.name} <span className="muted small">{d.type === "term" ? "Term" : d.type}, version {d.version}</span></h3>
              <p>{d.definition}</p>
              <p><span className="muted">Formula: </span><span className="strong">{d.formula}</span></p>
              <table className="data">
                <thead><tr><th>Term</th><th>Meaning</th><th>Source field</th></tr></thead>
                <tbody>{d.terms.map((t) => <tr key={t.name}><th scope="row">{t.name}</th><td>{t.definition ?? d.definition}</td><td className="small">{t.source}</td></tr>)}</tbody>
              </table>
            </div>
          ))}
          <dl className="facts">
            <dt>Source</dt><dd>{meta.source}, {meta.dataset}</dd>
            <dt>Last refresh</dt><dd>{when(meta.as_of)}</dd>
            <dt>Period</dt><dd>{meta.period ? `${periodText(plan.period)} (from ${formatDate(meta.period.start)})` : "All dates"}</dd>
            <dt>Filters</dt><dd>{filters.length ? filters.map((f) => `${names.get(f.term) ?? f.term.replaceAll("_", " ")}: ${Array.isArray(f.value) ? f.value.join(", ") : String(f.value)}`).join("; ") : "None"}</dd>
            {meta.row_rules.length > 0 && <><dt>Access rules</dt><dd>{meta.row_rules.join(", ")}</dd></>}
            {result.card && <><dt>Calculated as</dt><dd>{result.card.basis}</dd></>}
            <dt>Sensitivity</dt><dd>{meta.sensitivity[0].toUpperCase() + meta.sensitivity.slice(1)}</dd>
          </dl>
        </div>
      )}
      {tab === "rows" && <Rows plan={plan} currency={currency} />}
      {tab === "query" && <><p className="muted">Values are sent as separate parameters and are not shown here.</p><pre className="code">{meta.query.text}</pre></>}
    </Dialog>
  );
}

function Rows({ plan, currency }: { plan: Plan; currency: string }) {
  const request = useQuery<RawRows>({ queryKey: ["rows", plan], queryFn: () => api.post<RawRows>("/queries/rows", { plan }) });
  return (
    <Loaded request={request} height={300}>
      {(data) => {
        const columns = data.columns.map<Column>((c) => ({ key: c.key, label: c.label, role: "dimension", type: c.type }));
        const hidden = data.columns.filter((c) => c.masked);
        const masked = new Set(hidden.map((c) => c.key));
        return (
          <>
            <p className="muted">
              {data.truncated ? `The first ${data.limit.toLocaleString("en-US")} rows` : `${data.rows.length.toLocaleString("en-US")} rows`}.
              {hidden.length > 0 && ` Hidden for you: ${hidden.map((c) => c.label.toLowerCase()).join(", ")}.`}
            </p>
            <div className="scroll" style={{ maxHeight: 420 }}>
              <table className="data">
                <thead><tr>{columns.map((c) => <th key={c.key} scope="col">{c.label}</th>)}</tr></thead>
                <tbody>
                  {data.rows.map((row, i) => (
                    <tr key={i}>{columns.map((c) => <td key={c.key} className={typeof row[c.key] === "number" ? "num" : "nowrap"}>{masked.has(c.key) ? <span className="muted">Hidden</span> : typeof row[c.key] === "number" ? (row[c.key] as number).toLocaleString("en-US") : formatCell(row[c.key], c, currency)}</td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        );
      }}
    </Loaded>
  );
}
