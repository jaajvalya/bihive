// Pieces shared by the KPI, glossary and approval screens.
import { Link } from "react-router-dom";

import { formatValue } from "../lib/format";
import { useMe } from "../lib/hooks";
import type { UsedBy, Version } from "../lib/types";

export function UsedByList({ used }: { used: UsedBy }) {
  if (!used.indicators.length && !used.dashboards.length && !used.reports.length) return <p className="muted">Nothing uses this yet.</p>;
  return (
    <ul className="list">
      {used.indicators.map((i) => <li key={i.key} className="entry"><Link className="grow" to={`/indicators/${i.key}`}>{i.name}</Link><span className="muted small">{i.kind}</span></li>)}
      {used.dashboards.map((d) => <li key={d.id} className="entry"><Link className="grow" to={`/dashboards/${d.id}`}>{d.name}</Link><span className="muted small">{d.published ? "Dashboard" : "Draft dashboard"}</span></li>)}
      {used.reports.map((r) => <li key={r.id} className="entry"><span className="grow">{r.name}</span><span className="muted small">Report</span></li>)}
    </ul>
  );
}

function show(value: unknown, unit: string, currency: string): string {
  if (value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length)) return "Not set";
  if (typeof value === "number") return formatValue(value, unit, currency);
  if (Array.isArray(value)) return value.map((v) => show(v, unit, currency)).join(", ");
  if (typeof value === "object") {
    const target = value as Record<string, unknown>;
    if ("target" in target) {
      const place = target.dimension_value ? `${target.dimension_value}: ` : "";
      return `${place}target ${show(target.target, unit, currency)}, critical ${show(target.critical, unit, currency)}${target.valid_from ? `, from ${target.valid_from}` : ""}`;
    }
    return Object.entries(target).filter(([, v]) => v).map(([k, v]) => `${k.replaceAll("_", " ")} ${String(v)}`).join(", ");
  }
  return String(value).replaceAll(/\{([a-z0-9_]+)\}/g, (_, slug: string) => slug.replaceAll("_", " "));
}

export function Changes({ changes, unit = "" }: { changes: Version["changes"]; unit?: string }) {
  const me = useMe();
  if (!changes.length) return <p className="muted">This is the first version.</p>;
  return (
    <table className="data" style={{ marginTop: 10 }}>
      <thead><tr><th>Part</th><th>Now</th><th>New</th></tr></thead>
      <tbody>{changes.map((c) => <tr key={c.field}><th scope="row">{c.field.replaceAll("_", " ").replace(/^./, (x) => x.toUpperCase())}</th><td>{show(c.old, unit, me.rules.currency)}</td><td>{show(c.new, unit, me.rules.currency)}</td></tr>)}</tbody>
    </table>
  );
}
