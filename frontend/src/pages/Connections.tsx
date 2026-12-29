import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../lib/api";
import { when } from "../lib/format";
import { useLoad, usePeople, useReload } from "../lib/hooks";
import { StateBadge } from "../ui/status";
import { Dialog, Empty, Field, Loaded, PageHead, Problem, Select, useTask, useToast } from "../ui/ui";

interface Connector {
  id: string;
  name: string;
  description: string;
  available: boolean;
  fields: { name: string; label: string; placeholder?: string; required: boolean }[];
  secret: { label: string; expires: boolean } | null;
}
interface Connection {
  id: string;
  name: string;
  connector: string;
  connector_name: string;
  status: string;
  status_message: string;
  checked_at: string | null;
  last_sync_at: string | null;
  datasets: number;
}

export function Connections() {
  const list = useLoad<{ items: Connection[] }>(["connections"], "/connections");
  const connectors = useLoad<{ items: Connector[] }>(["connectors"], "/connectors");
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHead title="Connections" sub="Read-only sources. Secrets are kept outside the database.">
        <button type="button" className="btn main-action" onClick={() => setOpen(true)}>New connection</button>
      </PageHead>
      <Loaded request={list} height={240}>
        {({ items }) => items.length ? (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Name</th><th>Source</th><th>State</th><th className="num">Datasets</th><th>Last sync</th></tr></thead>
              <tbody>{items.map((c) => (
                <tr key={c.id}>
                  <th scope="row"><Link to={`/connections/${c.id}`}>{c.name}</Link>{c.status_message && <><br /><span className="muted small">{c.status_message}</span></>}</th>
                  <td>{c.connector_name}</td>
                  <td><StateBadge state={c.status} /></td>
                  <td className="num">{c.datasets}</td>
                  <td>{when(c.last_sync_at)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <Empty title="No connections yet" />}
      </Loaded>
      <section className="card" style={{ marginTop: 16 }}>
        <h2 style={{ marginBottom: 8 }}>Connectors</h2>
        <ul className="list">{(connectors.data?.items ?? []).map((c) => <li key={c.id} className="entry"><span className="grow"><span className="strong">{c.name}</span><br /><span className="muted small">{c.description}</span></span>{c.available ? <span className="badge good">Ready</span> : <span className="badge plain">Phase 2</span>}</li>)}</ul>
      </section>
      {open && <NewConnection connectors={(connectors.data?.items ?? []).filter((c) => c.available)} onClose={() => setOpen(false)} />}
    </>
  );
}

function NewConnection({ connectors, onClose }: { connectors: Connector[]; onClose: () => void }) {
  const people = usePeople();
  const reload = useReload();
  const toast = useToast();
  const [connector, setConnector] = useState(connectors[0]?.id ?? "databricks");
  const info = connectors.find((c) => c.id === connector);
  const [name, setName] = useState("");
  const [config, setConfig] = useState<Record<string, string>>({});
  const [secret, setSecret] = useState("");
  const [expires, setExpires] = useState("");
  const [owner, setOwner] = useState("");
  const [checks, setChecks] = useState<{ name: string; status: string; message: string; next_step: string }[] | null>(null);
  const { busy, problem, run } = useTask();
  const body = { name: name || "Connection", connector, config, secret, secret_expires_at: expires || null, owner_id: owner || null, sync_every_hours: 24 };
  const test = () => run(async () => setChecks((await api.post<{ checks: typeof checks }>("/connections/test", body)).checks));
  const save = () => run(async () => {
    await api.post("/connections", body);
    await reload("connections");
    toast("Connection saved");
    onClose();
  });
  return (
    <Dialog title="New connection" size="wide" onClose={onClose} foot={<>
      <button type="button" className="btn" disabled={busy || !info} onClick={test}>Test</button>
      <button type="button" className="btn main-action" disabled={busy || !name.trim() || !secret} onClick={save}>Save connection</button>
    </>}>
      <Field label="Connector"><Select value={connector} onChange={(id) => { setConnector(id); setConfig({}); setChecks(null); }} options={connectors.map((c) => ({ value: c.id, label: c.name }))} /></Field>
      <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} /></Field>
      {info?.fields.map((f) => <Field key={f.name} label={f.label}><input value={config[f.name] ?? ""} placeholder={f.placeholder} required={f.required} onChange={(e) => setConfig({ ...config, [f.name]: e.target.value })} /></Field>)}
      {info?.secret && <Field label={info.secret.label} hint="Shown only while you type it"><input type="password" value={secret} autoComplete="off" onChange={(e) => setSecret(e.target.value)} /></Field>}
      {info?.secret?.expires && <Field label="Secret expires on"><input type="date" value={expires} onChange={(e) => setExpires(e.target.value)} /></Field>}
      <Field label="Owner"><Select value={owner} onChange={setOwner} empty="Me" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
      {checks && <ul className="list">{checks.map((c) => <li key={c.name} className="entry"><span className="grow">{c.name}<br /><span className="muted small">{c.message} {c.next_step}</span></span><StateBadge state={c.status} /></li>)}</ul>}
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}
