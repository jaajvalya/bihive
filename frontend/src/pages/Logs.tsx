import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { query } from "../lib/api";
import { when } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { StateBadge } from "../ui/status";
import { Empty, Field, Loaded, PageHead, Tabs } from "../ui/ui";

type Kind = "audit" | "queries" | "ai" | "system";
const KINDS: [Kind, string][] = [["audit", "Audit"], ["queries", "Queries"], ["ai", "AI calls"], ["system", "System"]];
const COLUMNS: Record<Kind, [string, string][]> = {
  audit: [["at", "When"], ["user_name", "Person"], ["action", "Action"], ["object_name", "Item"], ["result", "Result"]],
  queries: [["at", "When"], ["user_name", "Person"], ["purpose", "Purpose"], ["dataset_path", "Dataset"], ["outcome", "Result"], ["duration_ms", "Milliseconds"], ["rows", "Rows"]],
  ai: [["at", "When"], ["user_name", "Person"], ["feature", "Feature"], ["model", "Model"], ["outcome", "Result"], ["tokens_in", "Tokens in"], ["cost_usd", "Cost"]],
  system: [["at", "When"], ["severity", "Level"], ["area", "Area"], ["message", "Message"]],
};

export function Logs() {
  const [params, setParams] = useSearchParams();
  const kind = (KINDS.some(([id]) => id === params.get("tab")) ? params.get("tab") : "audit") as Kind;
  const [user, setUser] = useState("");
  const [action, setAction] = useState("");
  const [result, setResult] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [cursor, setCursor] = useState("");
  const filters = { user, action, result, since, until, cursor, limit: 50 };
  const page = useLoad<{ items: Record<string, string | number | null>[]; next_cursor: string | null }>(["logs", kind, filters], `/logs/${kind}${query(filters)}`);
  const exportUrl = `/api/v1/logs/${kind}/export${query({ user, action, result, since, until })}`;
  return (
    <>
      <PageHead title="Logs" sub="Audit, queries, AI calls and system events. Logs cannot be changed.">
        <a className="btn" href={exportUrl}>Download CSV</a>
      </PageHead>
      <Tabs label="Logs" value={kind} onChange={(value) => { setCursor(""); setParams({ tab: value }); }} tabs={KINDS} />
      <div className="card filters" style={{ marginBottom: 16 }}>
        <Field label="Person"><input value={user} onChange={(e) => { setUser(e.target.value); setCursor(""); }} /></Field>
        <Field label={kind === "audit" ? "Action" : kind === "queries" ? "Purpose" : kind === "ai" ? "Feature" : "Area"}><input value={action} onChange={(e) => { setAction(e.target.value); setCursor(""); }} /></Field>
        <Field label="Result"><input value={result} onChange={(e) => { setResult(e.target.value); setCursor(""); }} /></Field>
        <Field label="From"><input type="date" value={since} onChange={(e) => { setSince(e.target.value); setCursor(""); }} /></Field>
        <Field label="To"><input type="date" value={until} onChange={(e) => { setUntil(e.target.value); setCursor(""); }} /></Field>
      </div>
      <Loaded request={page} height={320}>
        {({ items, next_cursor }) => items.length ? (
          <>
            <div className="card scroll" style={{ padding: 0 }}>
              <table className="data">
                <thead><tr>{COLUMNS[kind].map(([key, label]) => <th key={key}>{label}</th>)}</tr></thead>
                <tbody>{items.map((row) => (
                  <tr key={String(row.id)}>
                    {COLUMNS[kind].map(([key]) => (
                      <td key={key}>{key === "at" ? when(String(row.at)) : key === "result" || key === "outcome" || key === "severity" ? <StateBadge state={String(row[key] ?? "")} /> : key === "message" && row.link ? <Link to={String(row.link)}>{String(row.message)}</Link> : String(row[key] ?? "")}</td>
                    ))}
                  </tr>
                ))}</tbody>
              </table>
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              {cursor && <button type="button" className="btn" onClick={() => setCursor("")}>Newest</button>}
              {next_cursor && <button type="button" className="btn" onClick={() => setCursor(next_cursor)}>Older</button>}
            </div>
          </>
        ) : <Empty title="No entries match" />}
      </Loaded>
    </>
  );
}
