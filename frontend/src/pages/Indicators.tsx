import { useState } from "react";
import { Link } from "react-router-dom";

import { formatDate, formatValue } from "../lib/format";
import { useCan, useLoad, useMe } from "../lib/hooks";
import type { Indicator } from "../lib/types";
import { StateBadge, StatusBadge } from "../ui/status";
import { Empty, Field, Loaded, PageHead, Select, Toggle } from "../ui/ui";

export function Indicators() {
  const me = useMe();
  const can = useCan();
  const all = useLoad<{ items: Indicator[] }>(["indicators"], "/indicators");
  const [kind, setKind] = useState("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  return (
    <>
      <PageHead title="KPIs and KRIs" sub="One approved definition for each number, with its target and status">
        {can("indicators.define") && <Link className="btn main-action" to="/indicators/new">New KPI or KRI</Link>}
      </PageHead>
      <Loaded request={all} height={360}>
        {({ items }) => {
          const text = q.trim().toLowerCase();
          const shown = items.filter((i) => (!kind || i.kind === kind) && (!status || i.status === status) && (!text || `${i.name} ${i.description} ${i.domain} ${i.owner}`.toLowerCase().includes(text)));
          return (
            <>
              <div className="card filters" style={{ marginBottom: 16 }}>
                <div className="field" style={{ flex: "0 0 auto" }}><span>Type</span><Toggle label="Type" value={kind} onChange={setKind} options={[{ value: "", label: "All" }, { value: "KPI", label: "KPI" }, { value: "KRI", label: "KRI" }]} /></div>
                <Field label="Status"><Select value={status} onChange={setStatus} empty="Any status" options={[{ value: "on_target", label: "On target" }, { value: "watch", label: "Watch" }, { value: "critical", label: "Critical" }]} /></Field>
                <Field label="Find"><input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, domain or owner" /></Field>
              </div>
              <div className="card scroll" style={{ padding: 0 }}>
                {shown.length ? (
                  <table className="data">
                    <thead><tr><th>Name</th><th>Type</th><th>Domain</th><th className="num">Latest</th><th className="num">Target</th><th>Status</th><th>Owner</th><th>Definition</th></tr></thead>
                    <tbody>{shown.map((i) => {
                      const target = i.targets.find((t) => !t.dimension);
                      return (
                        <tr key={i.key}>
                          <th scope="row"><Link to={`/indicators/${i.key}`}>{i.name}</Link></th>
                          <td>{i.kind}</td><td>{i.domain || "Not set"}</td>
                          <td className="num" title={i.period ? `Period from ${formatDate(i.period)}` : undefined}>{i.value === null || i.value === undefined ? <span className="muted">Not judged yet</span> : formatValue(i.value, i.unit, me.rules.currency)}</td>
                          <td className="num">{target ? formatValue(target.target, i.unit, me.rules.currency) : "Not set"}</td>
                          <td>{i.status && i.status !== "none" ? <StatusBadge status={i.status} /> : <span className="muted">None</span>}</td>
                          <td>{i.owner || "Not set"}</td>
                          <td className="nowrap">{i.state === "approved" && !i.pending_state ? <span className="muted">Version {i.version}</span> : <StateBadge state={i.pending_state ?? i.state} />}</td>
                        </tr>
                      );
                    })}</tbody>
                  </table>
                ) : <Empty title={items.length ? "Nothing matches" : "No KPIs or KRIs yet"} />}
              </div>
            </>
          );
        }}
      </Loaded>
    </>
  );
}
