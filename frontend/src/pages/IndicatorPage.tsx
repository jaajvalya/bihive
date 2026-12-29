import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { Tile, type PageState } from "../board/Tile";
import { api } from "../lib/api";
import { formatDate, formatValue, when } from "../lib/format";
import { useCan, useCatalog, useLoad, useMe, usePeople, useReload } from "../lib/hooks";
import type { Indicator, UsedBy, Version } from "../lib/types";
import { useNames } from "../ui/inputs";
import { StateBadge } from "../ui/status";
import { Confirm, Loaded, PageHead, Popover, useTask, useToast } from "../ui/ui";
import { Changes, UsedByList } from "./parts";

interface Full extends Indicator {
  pending: Indicator | null;
  versions: Version[];
  used_by: UsedBy;
  following: boolean;
  muted_until: string | null;
  terms: string[];
}
const NOTHING: PageState = { period: null, terms: {} };

export function IndicatorPage() {
  const { key = "" } = useParams();
  const request = useLoad<Full>(["indicator", key], `/indicators/${key}`);
  return <Loaded request={request} height={500}>{(item) => <View key={item.key} item={item} />}</Loaded>;
}

function View({ item }: { item: Full }) {
  const me = useMe();
  const can = useCan();
  const go = useNavigate();
  const reload = useReload();
  const toast = useToast();
  const people = usePeople();
  const catalog = useCatalog();
  const name = useNames();
  const { busy, run } = useTask();
  const [ask, setAsk] = useState("");
  const newest = item.pending ?? item;
  const person = (id: string | null) => people.data?.items.find((p) => p.id === id)?.name ?? "Not set";
  const act = (work: () => Promise<unknown>, done: string) => run(async () => {
    await work();
    await reload("indicator", "indicators", "approvals", "catalog");
    toast(done);
  }).then((ok) => !ok && toast("That did not work. Reload the page and try again.", { bad: true }));
  const generate = (kind: "dashboard" | "report") => run(async () => {
    const made = await api.post<{ id: string; kind: string }>("/dashboards/generate", { indicators: [item.slug], name: item.name, kind });
    await reload("dashboards", "reports", "home");
    go(made.kind === "report" ? `/reports/${made.id}` : `/dashboards/${made.id}?draft=1`);
  });
  const by = item.breakdowns.find((b) => catalog.data?.dimensions.some((d) => d.slug === b));
  const muted = item.muted_until && new Date(item.muted_until) > new Date();
  const approved = item.state === "approved";
  return (
    <>
      <PageHead title={item.name} sub={<>{item.kind}{item.domain && ` in ${item.domain}`}. Version {item.version}. {item.pending && <>Version {item.pending.version} is {item.pending.state === "in_review" ? "waiting for approval" : "a draft"}.</>}</>}>
        {item.following ? (
          <Popover label={muted ? "Alerts muted" : "Following"} right>
            {(close) => <>
              {[1, 7, 30].map((days) => <button key={days} type="button" className="item" onClick={() => { close(); void act(() => api.put(`/indicators/${item.key}/alert`, { days }), "Alerts are muted"); }}>Mute alerts for {days === 1 ? "1 day" : `${days} days`}</button>)}
              {muted && <button type="button" className="item" onClick={() => { close(); void act(() => api.put(`/indicators/${item.key}/alert`, { days: 0 }), "Alerts are on again"); }}>Turn alerts on again</button>}
              <button type="button" className="item" onClick={() => { close(); void act(() => api.remove(`/indicators/${item.key}/alert`), "You no longer follow this"); }}>Stop following</button>
            </>}
          </Popover>
        ) : approved && <button type="button" className="btn" disabled={busy} onClick={() => act(() => api.put(`/indicators/${item.key}/alert`, { days: 0 }), "You will get an alert when the status changes")}>Follow</button>}
        {can("indicators.define") && <>
          {newest.state === "in_review" ? <button type="button" className="btn" disabled={busy} onClick={() => act(() => api.post(`/indicators/${item.key}/withdraw`), "Withdrawn from review")}>Withdraw</button> : <Link className="btn" to={`/indicators/${item.key}/edit`}>Edit</Link>}
          {newest.state === "draft" && <button type="button" className="btn main-action" disabled={busy} onClick={() => act(() => api.post(`/indicators/${item.key}/submit`), "Sent for approval")}>Submit for approval</button>}
        </>}
        {approved && can("dashboards.create") && newest.state !== "draft" && (
          <Popover label="Generate" className="btn main-action" right>
            {() => <>
              <button type="button" className="item" onClick={() => generate("dashboard")}>Dashboard</button>
              <button type="button" className="item" onClick={() => generate("report")}>Report</button>
            </>}
          </Popover>
        )}
      </PageHead>
      <div className="cols wide-left">
        <div className="stack">
          {approved && (
            <div className="board" style={{ marginTop: 0 }}>
              <div style={{ gridColumn: "1 / span 4", gridRow: "1 / span 2", display: "grid" }}><Tile page={NOTHING} currency={me.rules.currency} catalog={catalog.data} tile={{ title: item.name, chart: "card", plan: { measures: [{ indicator: item.slug }], dimensions: [], period: { last: 1, unit: item.grain } }, options: {}, x: 0, y: 0, w: 4, h: 2 }} /></div>
              <div style={{ gridColumn: "1 / span 12", gridRow: "3 / span 4", display: "grid" }}><Tile page={NOTHING} currency={me.rules.currency} catalog={catalog.data} tile={{ title: `${item.name} over time`, chart: me.rules.trend_chart, plan: { measures: [{ indicator: item.slug }], dimensions: [item.grain], period: { last: item.grain === "day" ? 60 : 12, unit: item.grain } }, options: {}, x: 0, y: 2, w: 12, h: 4 }} /></div>
              {by && <div style={{ gridColumn: "1 / span 12", gridRow: "7 / span 4", display: "grid" }}><Tile page={NOTHING} currency={me.rules.currency} catalog={catalog.data} tile={{ title: `${item.name} by ${name(by).toLowerCase()}`, chart: "bar", plan: { measures: [{ indicator: item.slug }], dimensions: [by], period: { last: 12, unit: "month" } }, options: {}, x: 0, y: 6, w: 12, h: 4 }} /></div>}
            </div>
          )}
          {item.pending && <section className="card"><h2>Changes in version {item.pending.version}</h2><Changes changes={item.versions.find((v) => v.version === item.pending!.version)?.changes ?? []} unit={item.pending.unit} /></section>}
          <section className="card">
            <h2 style={{ marginBottom: 10 }}>Version history</h2>
            <table className="data">
              <thead><tr><th>Version</th><th>State</th><th>Written by</th><th>Approved by</th><th /></tr></thead>
              <tbody>{item.versions.map((v) => (
                <tr key={v.id}><th scope="row">{v.version}</th><td><StateBadge state={v.state} /></td><td>{v.author || "Not known"}<br /><span className="muted small">{when(v.created_at)}</span></td><td>{v.approver ? <>{v.approver}<br /><span className="muted small">{when(v.approved_at)}</span></> : ""}</td>
                  <td>{can("indicators.define") && v.state === "retired" && newest.state === "approved" && <button type="button" className="link" disabled={busy} onClick={() => act(() => api.post(`/indicators/${item.key}/restore/${v.version}`), `Version ${v.version} is copied to a new draft`)}>Copy to a new draft</button>}</td></tr>
              ))}</tbody>
            </table>
          </section>
        </div>
        <div className="stack">
          <section className="card stack tight">
            <h2>Definition</h2>
            <p>{item.description || <span className="muted">No description</span>}</p>
            <dl className="facts">
              <dt>Formula</dt><dd className="strong">{item.formula_text}</dd>
              <dt>Good direction</dt><dd>{item.direction === "lower" ? "Lower is better" : "Higher is better"}</dd>
              <dt>Time grain</dt><dd>{item.grain[0].toUpperCase() + item.grain.slice(1)}</dd>
              <dt>Breakdowns</dt><dd>{item.breakdowns.map(name).join(", ") || "None"}</dd>
              <dt>Owner</dt><dd>{person(item.owner_id)}</dd>
              {item.kind === "KRI" && <><dt>Risk category</dt><dd>{item.risk_category}</dd><dt>Risk appetite</dt><dd>{item.risk_appetite || "Not set"}</dd><dt>Escalation contact</dt><dd>{person(item.escalation_contact_id)}</dd></>}
              {item.linked_kpis.length > 0 && <><dt>Linked KPIs</dt><dd>{item.linked_kpis.map(name).join(", ")}</dd></>}
            </dl>
          </section>
          <section className="card">
            <h2 style={{ marginBottom: 10 }}>Targets</h2>
            {item.targets.length ? (
              <table className="data">
                <thead><tr><th>Applies to</th><th className="num">Target</th><th className="num">Critical</th></tr></thead>
                <tbody>{item.targets.map((t, i) => <tr key={i}><th scope="row">{t.dimension ? t.dimension_value : "Everything"}{(t.valid_from || t.valid_to) && <><br /><span className="muted small">{t.valid_from ? `from ${formatDate(t.valid_from)}` : ""} {t.valid_to ? `to ${formatDate(t.valid_to)}` : ""}</span></>}</th><td className="num">{formatValue(t.target, item.unit, me.rules.currency)}</td><td className="num">{formatValue(t.critical, item.unit, me.rules.currency)}</td></tr>)}</tbody>
              </table>
            ) : <p className="muted">No target is set.</p>}
          </section>
          <section className="card"><h2 style={{ marginBottom: 10 }}>Used by</h2><UsedByList used={item.used_by} /></section>
          {can("indicators.define") && <button type="button" className="link" style={{ alignSelf: "flex-start" }} onClick={() => setAsk("remove")}>{newest.state === "draft" ? "Delete this draft" : `Retire this ${item.kind}`}</button>}
        </div>
      </div>
      {ask && <Confirm title={newest.state === "draft" ? "Delete this draft?" : `Retire ${item.name}?`} text={newest.state === "draft" ? "The draft is removed. An approved version stays in use." : "It can no longer be used in new dashboards. This works only when nothing uses it."} action={newest.state === "draft" ? "Delete draft" : "Retire"} danger onClose={() => setAsk("")}
        onConfirm={async () => { await api.remove(`/indicators/${item.key}`); setAsk(""); await reload("indicators", "catalog"); if (item.pending) await reload("indicator"); else go("/indicators"); }} />}
    </>
  );
}
