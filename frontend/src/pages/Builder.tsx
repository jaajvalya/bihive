// KPI and KRI builder: definition, limits, a check against real data, and generation.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { Chart } from "../charts/Chart";
import { api, message } from "../lib/api";
import { complete, isTerm, sign, toText, toTokens, type Token } from "../lib/formula";
import { formatValue, UNIT_NAMES } from "../lib/format";
import { useCatalog, useLoad, useMe, usePeople, useReload } from "../lib/hooks";
import { useLeaveGuard } from "../lib/leave";
import type { Indicator, Result, Target } from "../lib/types";
import { DomainInput, useNames, ValueInput } from "../ui/inputs";
import { StatusBadge } from "../ui/status";
import { Bones, Field, Loaded, MultiPick, PageHead, Problem, Select, Toggle, useTask, useToast } from "../ui/ui";
import type { Status } from "../lib/types";

type Limit = Omit<Target, "target" | "critical"> & { target: number | null; critical: number | null };
interface Draft {
  kind: "KPI" | "KRI";
  name: string;
  description: string;
  domain: string;
  unit: string;
  direction: string;
  grain: string;
  breakdowns: string[];
  owner_id: string | null;
  risk_category: string;
  risk_appetite: string;
  escalation_contact_id: string | null;
  linked_kpis: string[];
}
const BLANK: Draft = { kind: "KPI", name: "", description: "", domain: "", unit: "percent", direction: "lower", grain: "month", breakdowns: [], owner_id: null, risk_category: "", risk_appetite: "", escalation_contact_id: null, linked_kpis: [] };
const EVERYTHING: Limit = { target: null, critical: null, dimension: null, dimension_value: null, valid_from: null, valid_to: null };

export function Builder() {
  const { key } = useParams();
  const request = useLoad<Indicator & { pending: Indicator | null }>(["indicator", key], `/indicators/${key}`, { enabled: key !== undefined, stale: 0 });
  if (key === undefined) return <Form />;
  return <Loaded request={request} height={500}>{(item) => <Form key={item.key} start={item.pending ?? item} />}</Loaded>;
}

function pickDraft(item: Indicator): Draft {
  return Object.fromEntries(Object.keys(BLANK).map((name) => [name, item[name as keyof Draft]])) as unknown as Draft;
}

function Form({ start }: { start?: Indicator }) {
  const me = useMe();
  const go = useNavigate();
  const toast = useToast();
  const reload = useReload();
  const catalog = useCatalog();
  const people = usePeople();
  const name = useNames();
  const [draft, setDraft] = useState<Draft>(() => (start ? pickDraft(start) : { ...BLANK, owner_id: me.id }));
  const [tokens, setTokens] = useState<Token[]>(() => toTokens(start?.formula ?? ""));
  const [limits, setLimits] = useState<Limit[]>(() => (start?.targets.length ? start.targets : [EVERYTHING]));
  const [known, setKnown] = useState<number | null>(null);
  const [dirty, setDirty] = useState(false);
  const { busy, problem, run } = useTask();
  const guard = useLeaveGuard(dirty);
  const set = (patch: Partial<Draft>) => { setDraft((old) => ({ ...old, ...patch })); setDirty(true); };
  const setFormula = (next: Token[]) => { setTokens(next); setDirty(true); };
  const setLimit = (index: number, patch: Partial<Limit>) => { setLimits((old) => old.map((l, i) => (i === index ? { ...l, ...patch } : l))); setDirty(true); };

  const filled = limits.filter((l) => l.target !== null && l.critical !== null && (!l.dimension || l.dimension_value));
  const body = { ...draft, formula: toText(tokens), targets: filled.map((l) => ({ target: l.target, critical: l.critical, dimension: l.dimension, dimension_value: l.dimension_value, valid_from: l.valid_from, valid_to: l.valid_to })) };
  const ready = complete(tokens);
  const store = async () => {
    const half = limits.find((l) => (l.target === null) !== (l.critical === null));
    if (half) throw new Error("Give both a target and a critical limit, or leave both empty");
    const saved = start ? await api.put<Indicator>(`/indicators/${start.key}`, body, start.row_version) : await api.post<Indicator>("/indicators", body);
    guard.release();
    return saved;
  };
  const finish = (submit: boolean) => run(async () => {
    const saved = await store();
    if (submit) await api.post(`/indicators/${saved.key}/submit`);
    await reload("indicator", "indicators", "approvals");
    toast(submit ? "Sent for approval. A Data Steward will check it." : "Draft saved");
    go(`/indicators/${saved.key}`, { replace: true });
  });
  const generate = (kind: "dashboard" | "report") => run(async () => {
    const made = await api.post<{ id: string; kind: string }>("/dashboards/generate", { indicators: [start!.slug], name: start!.name, kind });
    await reload("dashboards", "reports", "home");
    guard.release();
    go(made.kind === "report" ? `/reports/${made.id}` : `/dashboards/${made.id}?draft=1`);
  });

  const main = limits[0];
  const text = (v: number | null) => formatValue(v, draft.unit, me.rules.currency);
  const lower = draft.direction === "lower";
  const kpis = catalog.data?.indicators.filter((i) => i.kind === "KPI") ?? [];
  const canGenerate = start && catalog.data?.indicators.some((i) => i.slug === start.slug);
  return (
    <>
      {guard.dialog}
      <PageHead title={start ? `Edit ${start.name}` : `New ${draft.kind}${draft.name ? `: ${draft.name}` : ""}`} sub={start?.state === "approved" ? "Saving makes a new draft version. The approved version stays in use until the new one is approved." : "Draft. Needs approval before others can use it"}>
        <button type="button" className="btn outline" disabled={busy} onClick={() => finish(false)}>Save draft</button>
        <button type="button" className="btn main-action" disabled={busy || !ready || !draft.name.trim()} onClick={() => finish(true)}>Submit for approval</button>
      </PageHead>
      {problem && <div style={{ marginBottom: 14 }}><Problem text={problem} /></div>}
      <div className="cols wide-left">
        <div className="stack">
          <section className="card stack">
            <h2>1 Definition</h2>
            <Toggle label="Type" value={draft.kind} onChange={(kind) => set({ kind: kind as "KPI" })} options={[{ value: "KPI", label: "KPI" }, { value: "KRI", label: "KRI" }]} />
            <div className="cols" style={{ gridTemplateColumns: "2fr 1fr 1.1fr" }}>
              <Field label="Name"><input value={draft.name} maxLength={200} onChange={(e) => set({ name: e.target.value })} /></Field>
              <Field label="Unit"><Select value={draft.unit} onChange={(unit) => set({ unit })} options={Object.entries(UNIT_NAMES).map(([value, label]) => ({ value, label }))} /></Field>
              <Field label="Good direction"><Select value={draft.direction} onChange={(direction) => set({ direction })} options={[{ value: "lower", label: "Lower is better" }, { value: "higher", label: "Higher is better" }]} /></Field>
            </div>
            <FormulaEditor tokens={tokens} onChange={setFormula} />
            <div className="cols three">
              <Field label="Time grain"><Select value={draft.grain} onChange={(grain) => set({ grain })} options={["day", "week", "month", "quarter", "year"].map((g) => ({ value: g, label: g[0].toUpperCase() + g.slice(1) }))} /></Field>
              <Field label="Breakdowns"><MultiPick value={draft.breakdowns} onChange={(breakdowns) => set({ breakdowns: breakdowns.slice(0, 8) })} all="None" options={(catalog.data?.dimensions ?? []).map((d) => ({ value: d.slug, label: d.name }))} /></Field>
              <Field label="Owner"><Select value={draft.owner_id ?? ""} onChange={(owner_id) => set({ owner_id })} empty="Choose an owner" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
            </div>
            <div className="cols" style={{ gridTemplateColumns: "2fr 1fr" }}>
              <Field label="Description"><textarea value={draft.description} onChange={(e) => set({ description: e.target.value })} placeholder="What it means and why it matters" /></Field>
              <Field label="Domain"><DomainInput value={draft.domain} onChange={(domain) => set({ domain })} /></Field>
            </div>
          </section>
          <section className="card stack">
            <h2>2 Target and thresholds</h2>
            {limits.map((limit, i) => <LimitRow key={i} limit={limit} first={i === 0} draft={draft} name={name} onChange={(patch) => setLimit(i, patch)} onRemove={() => { setLimits(limits.filter((_, n) => n !== i)); setDirty(true); }} />)}
            {main.target !== null && main.critical !== null && (
              <div className="bands" role="img" aria-label={`On target ${lower ? "up to" : "from"} ${text(main.target)}, critical ${lower ? "over" : "under"} ${text(main.critical)}`}>
                <div className="good">✓ On target: {lower ? "up to" : "from"} {text(main.target)}</div>
                <div className="watch">! Watch: {lower ? `over ${text(main.target)} to ${text(main.critical)}` : `under ${text(main.target)} to ${text(main.critical)}`}</div>
                <div className="bad">✕ Critical: {lower ? "over" : "under"} {text(main.critical)}</div>
              </div>
            )}
            <button type="button" className="link" style={{ alignSelf: "flex-start" }} onClick={() => setLimits([...limits, EVERYTHING])}>Add another target</button>
            {draft.kind === "KRI" ? (
              <div className="cols two">
                <Field label="Risk category"><input value={draft.risk_category} maxLength={100} onChange={(e) => set({ risk_category: e.target.value })} placeholder="For example Supply" /></Field>
                <Field label="Escalation contact"><Select value={draft.escalation_contact_id ?? ""} onChange={(v) => set({ escalation_contact_id: v || null })} empty="Choose a person" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
                <Field label="Risk appetite"><textarea value={draft.risk_appetite} onChange={(e) => set({ risk_appetite: e.target.value })} placeholder="How much risk is accepted" /></Field>
                <Field label="Linked KPIs"><MultiPick value={draft.linked_kpis} onChange={(linked_kpis) => set({ linked_kpis })} all="None" options={kpis.map((k) => ({ value: k.slug, label: k.name }))} /></Field>
              </div>
            ) : <p className="muted">KRIs also need a risk category, a risk appetite and an escalation contact.</p>}
          </section>
        </div>
        <div className="stack">
          <Preview body={body} ready={ready} known={known} setKnown={setKnown} />
          <section className="card stack tight">
            <h2>4 Generate</h2>
            <p>Create a card, a trend and a breakdown for this indicator.</p>
            <div className="row">
              <button type="button" className="btn outline" disabled={!canGenerate || busy} onClick={() => generate("dashboard")}>Generate dashboard</button>
              <button type="button" className="btn" disabled={!canGenerate || busy} onClick={() => generate("report")}>Generate report</button>
            </div>
            {!canGenerate && <p className="muted small">Available after approval.</p>}
          </section>
        </div>
      </div>
      <section className="card" style={{ marginTop: 16 }}><span className="strong">Alert:</span> the owner{draft.kind === "KRI" ? " and the escalation contact get" : " gets"} a notice in the app and by email when the status changes to Watch or Critical.</section>
    </>
  );
}

function FormulaEditor({ tokens, onChange }: { tokens: Token[]; onChange: (tokens: Token[]) => void }) {
  const catalog = useCatalog();
  const name = useNames();
  const [at, setAt] = useState(tokens.length);
  const [number, setNumber] = useState("");
  const place = Math.min(at, tokens.length);
  const insert = (token: Token) => { onChange([...tokens.slice(0, place), token, ...tokens.slice(place)]); setAt(place + 1); };
  const remove = (index: number) => { onChange(tokens.filter((_, i) => i !== index)); setAt(index); };
  const addNumber = () => { if (/^\d+(\.\d+)?$/.test(number)) { insert(number); setNumber(""); } };
  return (
    <div className="stack tight" role="group" aria-label="Formula">
      <span className="label">Formula, built from approved terms</span>
      <div className="formula" aria-live="polite">
        {!tokens.length && <span className="muted">Add a term below to start</span>}
        {tokens.map((token, i) => (
          <span key={i} style={{ display: "contents" }}>
            <button
              type="button" className={isTerm(token) || /^\d/.test(token) ? "chip" : "chip symbol"} aria-pressed={place === i + 1}
              title="Select to add after this. Press Delete to remove." onClick={() => setAt(i + 1)}
              onKeyDown={(e) => { if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); remove(i); } }}
            >
              {isTerm(token) ? name(token.slice(1, -1)) : sign(token)}
            </button>
          </span>
        ))}
      </div>
      <div className="row">
        <div style={{ width: 210 }}>
          <Select aria-label="Add a term" value="" empty="Add a term" onChange={(slug) => slug && insert(`{${slug}}`)} options={(catalog.data?.measures ?? []).map((m) => ({ value: m.slug, label: m.name }))} />
        </div>
        {["+", "-", "*", "/", "(", ")"].map((s) => <button key={s} type="button" className="btn small" aria-label={{ "+": "Plus", "-": "Minus", "*": "Times", "/": "Divided by", "(": "Open bracket", ")": "Close bracket" }[s]} onClick={() => insert(s)}>{sign(s)}</button>)}
        <input style={{ width: 90 }} aria-label="Number" placeholder="Number" value={number} onChange={(e) => setNumber(e.target.value)} onKeyDown={(e) => e.key === "Enter" && addNumber()} />
        <button type="button" className="btn small" disabled={!number} onClick={addNumber}>Add</button>
        <button type="button" className="link push" disabled={!tokens.length} onClick={() => remove(Math.max(0, place - 1))}>Remove {tokens[place - 1] ? `“${isTerm(tokens[place - 1]) ? name(tokens[place - 1].slice(1, -1)) : sign(tokens[place - 1])}”` : "last"}</button>
      </div>
    </div>
  );
}

function LimitRow({ limit, first, draft, name, onChange, onRemove }: { limit: Limit; first: boolean; draft: Draft; name: (slug: string) => string; onChange: (patch: Partial<Limit>) => void; onRemove: () => void }) {
  const values = useLoad<{ items: unknown[] }>(["filter-values", limit.dimension], `/filter-values?term=${limit.dimension}`, { enabled: limit.dimension !== null });
  return (
    <div className="row" style={{ alignItems: "flex-end" }}>
      <div style={{ width: 110 }}><Field label="Target"><ValueInput value={limit.target} unit={draft.unit} onChange={(target) => onChange({ target })} /></Field></div>
      <div style={{ width: 110 }}><Field label="Critical limit"><ValueInput value={limit.critical} unit={draft.unit} onChange={(critical) => onChange({ critical })} /></Field></div>
      <div style={{ width: 150 }}><Field label="Applies to"><Select value={limit.dimension ?? ""} empty="Everything" onChange={(v) => onChange({ dimension: v || null, dimension_value: null })} options={draft.breakdowns.map((b) => ({ value: b, label: `One ${name(b).toLowerCase()}` }))} /></Field></div>
      {limit.dimension && <div style={{ width: 150 }}><Field label={name(limit.dimension)}><Select value={limit.dimension_value ?? ""} empty="Choose" onChange={(v) => onChange({ dimension_value: v || null })} options={(values.data?.items ?? []).map((v) => ({ value: String(v), label: String(v) }))} /></Field></div>}
      <div style={{ width: 150 }}><Field label="From (optional)"><input type="date" value={limit.valid_from ?? ""} onChange={(e) => onChange({ valid_from: e.target.value || null })} /></Field></div>
      <div style={{ width: 150 }}><Field label="Until (optional)"><input type="date" value={limit.valid_to ?? ""} onChange={(e) => onChange({ valid_to: e.target.value || null })} /></Field></div>
      {!first && <button type="button" className="icon" aria-label="Remove this target" onClick={onRemove}>✕</button>}
    </div>
  );
}

interface PreviewResult extends Result {
  latest: number | null;
  check: { value: number; difference: number; matches: boolean } | null;
}

function Preview({ body, ready, known, setKnown }: { body: Record<string, unknown> & { unit: string; targets: unknown[]; name: string; kind: string; direction: string; grain: string }; ready: boolean; known: number | null; setKnown: (value: number | null) => void }) {
  const me = useMe();
  const [open, setOpen] = useState(false);
  // Asks again only after a short pause in typing.
  const wanted = useMemo(() => JSON.stringify({ indicator: { ...body, name: body.name || "Preview" }, known_value: known }), [body, known]);
  const [asked, setAsked] = useState("");
  useEffect(() => {
    const timer = setTimeout(() => setAsked(ready ? wanted : ""), 600);
    return () => clearTimeout(timer);
  }, [wanted, ready]);
  const request = useQuery<PreviewResult>({ queryKey: ["indicator-preview", asked], queryFn: ({ signal }) => api.post("/indicators/preview", JSON.parse(asked), { signal }), enabled: asked !== "", placeholderData: (old) => old, retry: false });
  const result = ready ? request.data : undefined;
  const general = (body.targets as Target[]).find((t) => !t.dimension);
  const last = result?.rows.at(-1);
  const count = result?.rows.length ?? 0;
  return (
    <section className="card stack tight">
      <div>
        <h2>3 Check against real data</h2>
        <p className="muted">{count ? `Last ${count} ${body.grain}s, all data you can see` : `Last 12 ${body.grain}s`}</p>
      </div>
      {!ready ? <p className="empty">Finish the formula to see real values.</p>
        : request.error ? <Problem text={message(request.error)} />
        : !result ? <Bones height={230} />
        : !count ? <p className="empty">The formula works, but there is no data for this period.</p>
        : <>
            <div style={{ height: 230, display: "flex" }}><Chart chart="line" title={body.name || "Preview"} result={{ ...result, target: general ? { target: general.target, critical: general.critical } : null }} context={{ currency: me.rules.currency }} /></div>
            <div className="row between"><span>Latest value <span className="strong">{formatValue(result.latest, body.unit, me.rules.currency)}</span></span>{last?.status && last.status !== "none" && <StatusBadge status={last.status as Status} />}</div>
            <div className="row" style={{ alignItems: "flex-end" }}>
              <div style={{ width: 180 }}><Field label={`Known value for the last ${body.grain}`}><ValueInput value={known} unit={body.unit} onChange={setKnown} /></Field></div>
              {result.check && known !== null && (result.check.matches ? <span className="badge good" style={{ marginBottom: 8 }}>✓ Matches the result</span> : <span className="badge watch" style={{ marginBottom: 8 }}>! Different by {formatValue(Math.abs(result.check.difference), body.unit, me.rules.currency)}</span>)}
            </div>
            <button type="button" className="link" style={{ alignSelf: "flex-start" }} aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide generated query" : "Show generated query"}</button>
            {open && <pre className="code">{result.meta.query.text}</pre>}
          </>}
    </section>
  );
}
