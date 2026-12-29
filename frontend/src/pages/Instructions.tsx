import { useState } from "react";

import { Tile } from "../board/Tile";
import { api } from "../lib/api";
import { formatValue, when } from "../lib/format";
import { useCan, useCatalog, useLoad, useMe, useReload } from "../lib/hooks";
import type { Limits } from "../lib/types";
import { StateBadge } from "../ui/status";
import { Empty, Field, Loaded, PageHead, Problem, Select, useTask, useToast } from "../ui/ui";

interface Row { item: string; current: string; new: string }
interface Change { op: string; rows: Row[]; check: string; message: string }
interface Question { phrase: string; text: string; options: { slug: string; label: string; kind: string }[] }
interface Proposal {
  id: string;
  text: string;
  status: string;
  changes: Change[];
  questions: Question[];
  message: string;
  engine: string;
  preview_indicator: string | null;
  preview_limits: Limits | null;
}
interface HistoryItem {
  id: string;
  text: string;
  status: string;
  changes: Change[];
  created_at: string;
  by: string;
  can_undo: boolean;
}

export function Instructions() {
  const me = useMe();
  const reload = useReload();
  const toast = useToast();
  const history = useLoad<{ items: HistoryItem[] }>(["instructions"], "/instructions");
  const [text, setText] = useState("Set the scrap rate target to 2% for all plants from January, turn it red above 2.5%, and add it to the Plant performance dashboard");
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const { busy, problem, run } = useTask();

  const preview = (answer = choices) => run(async () => {
    const found = await api.post<Proposal>("/instructions", { text, choices: answer });
    setProposal(found);
  });
  const answer = (phrase: string, slug: string) => {
    const next = { ...choices, [phrase]: slug };
    setChoices(next);
    void preview(next);
  };
  const confirm = () => run(async () => {
    const done = await api.post<{ applied: number; waiting_for_approval: number }>(`/instructions/${proposal!.id}/confirm`);
    toast(done.waiting_for_approval ? `${done.applied} changes saved. ${done.waiting_for_approval} wait for approval.` : `${done.applied} changes saved`);
    setProposal(null);
    setChoices({});
    await reload("instructions", "indicators", "dashboards", "catalog", "approvals");
  });
  const cancel = () => run(async () => {
    await api.post(`/instructions/${proposal!.id}/cancel`);
    setProposal(null);
    setChoices({});
  });

  const rows = proposal?.changes.flatMap((c) => c.rows.map((r) => ({ ...r, check: c.check, message: c.message }))) ?? [];
  const blocked = proposal?.changes.some((c) => c.check === "blocked") ?? false;
  return (
    <>
      <PageHead title="Instructions" sub="Describe a change. BIHive shows what it will do before anything is saved." />
      <section className="card" style={{ marginBottom: 16 }}>
        <div className="row" style={{ alignItems: "flex-start" }}>
          <div className="grow">
            <Field label="What should change?">
              <textarea value={text} maxLength={2000} onChange={(e) => { setText(e.target.value); setChoices({}); }} />
            </Field>
          </div>
          <button type="button" className="btn main-action" style={{ marginTop: 22 }} disabled={busy || text.trim().length < 3} onClick={() => preview({})}>{busy ? "Reading" : "Preview"}</button>
        </div>
        {problem && <div style={{ marginTop: 12 }}><Problem text={problem} /></div>}
      </section>
      {proposal && (
        <div className="cols" style={{ gridTemplateColumns: "minmax(0, 1.6fr) minmax(260px, 1fr)", marginBottom: 16 }}>
          <section className="card stack">
            <div>
              <h2>Proposed changes</h2>
              <p className="muted small">{rows.length} {rows.length === 1 ? "change" : "changes"} understood from your instruction. {proposal.engine === "built-in rules" ? "Read by built-in rules." : "Read by AI."}</p>
            </div>
            {proposal.message && <p className="note">{proposal.message}</p>}
            {proposal.questions.map((q) => (
              <div key={q.phrase} className="stack tight">
                <p>{q.text}</p>
                <div className="row">{q.options.map((o) => <button key={o.slug} type="button" className="btn small" onClick={() => answer(q.phrase, o.slug)}>{o.label}</button>)}</div>
              </div>
            ))}
            {rows.length > 0 && (
              <table className="data">
                <thead><tr><th>Item</th><th>Current</th><th>New</th><th>Check</th></tr></thead>
                <tbody>{rows.map((r, i) => (
                  <tr key={i}><th scope="row">{r.item}</th><td>{r.current || "Not set"}</td><td>{r.new}</td><td><StateBadge state={r.check} />{r.message && r.check !== "allowed" && <div className="muted small">{r.message}</div>}</td></tr>
                ))}</tbody>
              </table>
            )}
            {proposal.changes.some((c) => c.check === "needs_approval") && <p className="muted">The KPI change goes to the Data Steward. A dashboard change is saved as a draft.</p>}
            <div className="row">
              <button type="button" className="btn main-action" disabled={busy || blocked || proposal.questions.length > 0 || !rows.length} onClick={confirm}>Confirm changes</button>
              <button type="button" className="btn outline" onClick={() => setProposal(null)}>Edit</button>
              <button type="button" className="btn" disabled={busy} onClick={cancel}>Cancel</button>
            </div>
          </section>
          <Preview slug={proposal.preview_indicator} limits={proposal.preview_limits} currency={me.rules.currency} />
        </div>
      )}
      <section className="card" style={{ marginBottom: 16 }}>
        <h2 style={{ marginBottom: 10 }}>History</h2>
        <Loaded request={history}>
          {({ items }) => items.length ? (
            <table className="data">
              <thead><tr><th>Instruction</th><th>By</th><th>When</th><th>Result</th><th /></tr></thead>
              <tbody>{items.map((item) => (
                <tr key={item.id}>
                  <th scope="row">{item.text}</th>
                  <td>{item.by || "You"}</td>
                  <td>{when(item.created_at)}</td>
                  <td>{item.status === "applied" ? `${item.changes.reduce((n, c) => n + c.rows.length, 0)} changes saved` : "Undone"}</td>
                  <td>{item.can_undo && <button type="button" className="link" onClick={async () => { const done = await api.post<{ notes: string[] }>(`/instructions/${item.id}/undo`); toast(done.notes.filter(Boolean).join(" ") || "The change was undone"); await reload("instructions", "indicators", "dashboards", "catalog"); }}>Undo</button>}</td>
                </tr>
              ))}</tbody>
            </table>
          ) : <Empty title="No instructions yet" />}
        </Loaded>
      </section>
      <StandingRules />
    </>
  );
}

function Preview({ slug, limits, currency }: { slug: string | null; limits: Limits | null; currency: string }) {
  const catalog = useCatalog();
  const item = catalog.data?.indicators.find((i) => i.slug === slug);
  if (!slug || !item) return <section className="card"><h2>Preview</h2><p className="muted">A target change shows the indicator here.</p></section>;
  return (
    <section className="card stack tight">
      <h2>Preview</h2>
      <div style={{ height: 120 }}><Tile plain page={{ period: null, terms: {} }} currency={currency} catalog={catalog.data} tile={{ title: item.name, chart: "card", plan: { measures: [{ indicator: slug }], dimensions: [], period: { last: 1, unit: item.grain } }, options: {}, x: 0, y: 0, w: 4, h: 2 }} /></div>
      {limits && <p className="muted">Target {formatValue(limits.target, item.unit, currency)}, critical {formatValue(limits.critical, item.unit, currency)}</p>}
      <div style={{ height: 220, display: "grid" }}><Tile plain page={{ period: null, terms: {} }} currency={currency} catalog={catalog.data} tile={{ title: `${item.name}, last 6 ${item.grain}s`, chart: "line", plan: { measures: [{ indicator: slug }], dimensions: [item.grain], period: { last: 6, unit: item.grain } }, options: {}, x: 0, y: 0, w: 6, h: 4 }} /></div>
    </section>
  );
}

function StandingRules() {
  const can = useCan();
  const me = useMe();
  const rules = useLoad<{ items: { id: string; scope: string; rule: string; label: string; value: string }[]; in_force: Record<string, string>; rules: Record<string, string> }>(["rules"], "/standing-instructions");
  const reload = useReload();
  const toast = useToast();
  const [rule, setRule] = useState("trend_chart");
  const [value, setValue] = useState("line");
  const { busy, problem, run } = useTask();
  const save = () => run(async () => {
    await api.put("/standing-instructions", { rule, value, scope: rule === "fiscal_year_start_month" || (rule === "currency" && can("platform.manage")) ? "organisation" : "personal" });
    await reload("rules");
    toast("Rule saved");
  });
  return (
    <section className="card stack">
      <h2>Standing rules</h2>
      <p className="muted">Rules that stay in force. Amounts are not converted, because no exchange rates are connected. Only a Platform Admin can name the currency of the source data.</p>
      <Loaded request={rules}>
        {(data) => (
          <>
            <p>In force: currency {data.in_force.currency}, trends as a {data.in_force.trend_chart}, fiscal year starts in month {data.in_force.fiscal_year_start_month ?? me.settings.fiscal_year_start_month}.</p>
            <ul className="list">{data.items.map((item) => (
              <li key={item.id} className="entry"><span className="grow">{item.label}: {item.value} ({item.scope === "organisation" ? "everyone" : "only you"})</span>
                {(item.scope === "personal" || can("platform.manage")) && <button type="button" className="link" onClick={async () => { await api.remove(`/standing-instructions/${item.id}`); await reload("rules"); }}>Remove</button>}
              </li>
            ))}</ul>
            <div className="row" style={{ alignItems: "flex-end" }}>
              <div style={{ width: 240 }}><Field label="Rule"><Select value={rule} onChange={(next) => { setRule(next); setValue(next === "trend_chart" ? "line" : next === "currency" ? "USD" : "1"); }} options={Object.entries(data.rules).filter(([id]) => id !== "currency" || can("platform.manage")).filter(([id]) => id !== "fiscal_year_start_month" || can("platform.manage")).map(([id, label]) => ({ value: id, label }))} /></Field></div>
              <div style={{ width: 180 }}>
                {rule === "trend_chart" ? <Field label="Value"><Select value={value} onChange={setValue} options={[{ value: "line", label: "Line" }, { value: "area", label: "Area" }, { value: "bar", label: "Bar" }]} /></Field>
                  : rule === "fiscal_year_start_month" ? <Field label="Month"><Select value={value} onChange={setValue} options={"Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ").map((m, i) => ({ value: String(i + 1), label: m }))} /></Field>
                  : <Field label="Currency code"><input value={value} maxLength={3} onChange={(e) => setValue(e.target.value.toUpperCase())} /></Field>}
              </div>
              <button type="button" className="btn" disabled={busy} onClick={save}>Save rule</button>
            </div>
          </>
        )}
      </Loaded>
      {problem && <Problem text={problem} />}
    </section>
  );
}
