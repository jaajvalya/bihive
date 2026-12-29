import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../lib/api";
import { when } from "../lib/format";
import { useLoad, useReload } from "../lib/hooks";
import type { Dataset } from "../lib/types";
import { StateBadge } from "../ui/status";
import { Check, Confirm, Field, Loaded, PageHead, Problem, useTask, useToast } from "../ui/ui";

interface Connection {
  id: string;
  name: string;
  connector: string;
  connector_name: string;
  config: Record<string, string>;
  status: string;
  status_message: string;
  checked_at: string | null;
  last_sync_at: string | null;
  sync_every_hours: number;
  row_version: number;
  owner: string;
  datasets: number;
  has_secret: boolean;
}
interface Found { path: string; label: string; kind: string; description: string; selected: boolean }

export function ConnectionPage() {
  const { id = "" } = useParams();
  const request = useLoad<Connection>(["connection", id], `/connections/${id}`);
  return <Loaded request={request} height={400}>{(item) => <View key={item.id} item={item} />}</Loaded>;
}

function View({ item }: { item: Connection }) {
  const go = useNavigate();
  const reload = useReload();
  const toast = useToast();
  const datasets = useLoad<{ items: Dataset[] }>(["connection-datasets", item.id], `/connections/${item.id}/datasets`);
  const found = useLoad<{ items: Found[]; selected: string[] }>(["browse", item.id], `/connections/${item.id}/browse`);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [checks, setChecks] = useState<{ name: string; status: string; message: string; next_step: string }[] | null>(null);
  const [ask, setAsk] = useState(false);
  const [hours, setHours] = useState(item.sync_every_hours);
  const { busy, problem, run } = useTask();
  const selected = picked ?? found.data?.selected ?? [];
  useEffect(() => setPicked(null), [found.data]);
  const act = (work: () => Promise<unknown>, done: string) => run(async () => {
    await work();
    await reload("connection", "connections", "connection-datasets", "browse", "datasets");
    toast(done);
  });
  return (
    <>
      <PageHead title={item.name} sub={<>{item.connector_name}. Owner {item.owner || "not set"}. Checked {when(item.checked_at)}.</>}>
        <button type="button" className="btn" disabled={busy} onClick={() => act(async () => setChecks((await api.post<{ checks: typeof checks }>(`/connections/${item.id}/test`)).checks), "Test finished")}>Test</button>
        <button type="button" className="btn outline" disabled={busy} onClick={() => act(() => api.post(`/connections/${item.id}/sync`), "Sync started")}>Sync metadata</button>
        <button type="button" className="btn danger" onClick={() => setAsk(true)}>Delete</button>
      </PageHead>
      {item.status_message && <div className="note watch" style={{ marginBottom: 16 }}>{item.status_message}</div>}
      {problem && <div style={{ marginBottom: 16 }}><Problem text={problem} /></div>}
      {checks && <section className="card" style={{ marginBottom: 16 }}><h2>Test</h2><ul className="list">{checks.map((c) => <li key={c.name} className="entry"><span className="grow">{c.name}<br /><span className="muted small">{c.message} {c.next_step}</span></span><StateBadge state={c.status} /></li>)}</ul></section>}
      <div className="cols two">
        <section className="card stack">
          <h2>Datasets in use</h2>
          <p className="muted">Only the datasets you choose can be used in dashboards and reports.</p>
          <Loaded request={found}>
            {({ items }) => (
              <div className="stack tight">
                {items.map((d) => <Check key={d.path} checked={selected.includes(d.path)} onChange={(on) => setPicked(on ? [...selected, d.path] : selected.filter((p) => p !== d.path))}>{d.label} <span className="muted small">{d.path}</span></Check>)}
                <button type="button" className="btn main-action" disabled={busy} style={{ alignSelf: "flex-start" }} onClick={() => act(() => api.put(`/connections/${item.id}/selection`, { paths: selected }), "Selection saved")}>Save selection</button>
              </div>
            )}
          </Loaded>
        </section>
        <section className="card stack">
          <h2>Schedule</h2>
          <Field label="Sync every (hours)"><input type="number" min={1} max={168} value={hours} onChange={(e) => setHours(Number(e.target.value))} /></Field>
          <button type="button" className="btn" disabled={busy} style={{ alignSelf: "flex-start" }} onClick={() => act(() => api.put(`/connections/${item.id}`, { name: item.name, connector: item.connector, config: item.config, secret: "", owner_id: null, sync_every_hours: hours }, item.row_version), "Schedule saved")}>Save schedule</button>
          <p className="muted">Last sync {when(item.last_sync_at)}. {item.has_secret ? "A secret is stored." : "No secret is stored."}</p>
          <h2>Selected datasets</h2>
          <Loaded request={datasets}>
            {({ items }) => items.length ? <ul className="list">{items.map((d) => <li key={d.id} className="entry"><span className="grow">{d.label}<br /><span className="muted small">{d.field_count} fields</span></span><Link to={`/glossary?tab=technical`}>Describe</Link></li>)}</ul> : <p className="muted">None selected yet.</p>}
          </Loaded>
        </section>
      </div>
      {ask && <Confirm title={`Delete ${item.name}?`} text="The connection and its stored secret are removed. This is refused while a published dashboard uses its data." action="Delete connection" danger onClose={() => setAsk(false)}
        onConfirm={async () => { await api.remove(`/connections/${item.id}`); await reload("connections"); go("/connections"); }} />}
    </>
  );
}
