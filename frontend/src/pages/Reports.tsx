import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { ExportDialog } from "../board/ExportDialog";
import { PeriodPick } from "../board/PeriodPick";
import { TileGrid } from "../board/TileGrid";
import type { Shown } from "../board/Tile";
import { api } from "../lib/api";
import { periodText, when } from "../lib/format";
import { useCan, useCatalog, useLoad, usePeople, useReload } from "../lib/hooks";
import type { Filter, Period, Report } from "../lib/types";
import { useNames } from "../ui/inputs";
import { StateBadge } from "../ui/status";
import { Check, Dialog, Empty, Field, Loaded, MultiPick, PageHead, Problem, Select, Tabs, useTask, useToast } from "../ui/ui";

const BLANK = { measures: [] as string[], breakdowns: ["month"], period: { last: 12, unit: "month" } as Period, compare: false, filters: [] as Filter[], chart: "auto" };

export function Reports() {
  const { id } = useParams();
  const [params, setParams] = useSearchParams();
  const can = useCan();
  const tab = params.get("tab") === "schedules" && can("schedules.create") ? "schedules" : "reports";
  if (id) return <ReportView id={id} />;
  return (
    <>
      <PageHead title="Ad hoc reports" sub="Ask in your own words, check the form, then run the report" />
      {can("schedules.create") && <Tabs label="Reports" value={tab} onChange={(value) => setParams(value === "reports" ? {} : { tab: value })} tabs={[["reports", "Reports"], ["schedules", "Schedules"]]} />}
      {tab === "reports" ? <Ask /> : <Schedules preselect={params.get("dashboard") ?? ""} />}
    </>
  );
}

function Ask() {
  const catalog = useCatalog();
  const name = useNames();
  const go = useNavigate();
  const reload = useReload();
  const history = useLoad<{ items: Report[] }>(["reports"], "/reports");
  const [text, setText] = useState("");
  const [form, setForm] = useState(BLANK);
  const [notes, setNotes] = useState<string[]>([]);
  const [choices, setChoices] = useState<{ slug: string; label: string }[]>([]);
  const [engine, setEngine] = useState("");
  const { busy, problem, run } = useTask();
  const measures = [...(catalog.data?.indicators ?? []).map((i) => ({ value: i.slug, label: `${i.name} (${i.kind})` })), ...(catalog.data?.measures ?? []).map((m) => ({ value: m.slug, label: m.name }))];
  const breakdowns = [{ value: "month", label: "Month" }, { value: "quarter", label: "Quarter" }, { value: "year", label: "Year" }, { value: "week", label: "Week" }, { value: "day", label: "Day" }, ...(catalog.data?.dimensions ?? []).map((d) => ({ value: d.slug, label: d.name }))];
  const read = () => run(async () => {
    const found = await api.post<{ form: typeof BLANK; notes: string[]; choices: { slug: string; label: string }[]; engine: string }>("/reports/read", { text });
    setForm({ ...BLANK, ...found.form, filters: found.form.filters ?? [], breakdowns: found.form.breakdowns?.length ? found.form.breakdowns : ["month"] });
    setNotes(found.notes);
    setChoices(found.choices);
    setEngine(found.engine);
  });
  const start = () => run(async () => {
    const made = await api.post<Report>("/reports", { form, text, title: "" });
    await reload("reports", "home");
    go(`/reports/${made.id}`);
  });
  return (
    <div className="cols wide-left">
      <div className="stack">
        <section className="card stack">
          <Field label="What do you want to know?">
            <textarea value={text} maxLength={1000} onChange={(e) => setText(e.target.value)} placeholder="For example: scrap rate by plant for the last 6 months" />
          </Field>
          <button type="button" className="btn outline" disabled={busy || text.trim().length < 2} onClick={read} style={{ alignSelf: "flex-start" }}>{busy ? "Reading" : "Fill in the form"}</button>
          {engine && <p className="muted small">{engine === "built-in rules" ? "Filled in by built-in rules. Check it before you run." : "Filled in by AI. Check it before you run."}</p>}
          {notes.map((n) => <p key={n} className="note">{n}</p>)}
          {choices.length > 0 && <div className="row">{choices.map((c) => <button key={c.slug} type="button" className="btn small" onClick={() => setForm({ ...form, measures: [c.slug] })}>{c.label}</button>)}</div>}
          <div className="cols two">
            <Field label="Measures"><MultiPick value={form.measures} onChange={(measures_) => setForm({ ...form, measures: measures_.slice(0, 5) })} all="Choose up to 5" options={measures} /></Field>
            <Field label="Break down by"><MultiPick value={form.breakdowns} onChange={(breakdowns_) => setForm({ ...form, breakdowns: breakdowns_.slice(0, 2) })} all="Nothing" options={breakdowns} /></Field>
            <Field label="Period"><PeriodPick value={form.period} onChange={(period) => setForm({ ...form, period })} /></Field>
            <div className="row" style={{ minHeight: 40, alignSelf: "end" }}><Check checked={form.compare} onChange={(compare) => setForm({ ...form, compare })}>Compare with the period before</Check></div>
          </div>
          {form.filters.map((f, i) => (
            <div key={i} className="row">
              <span>{name(f.term)}: {Array.isArray(f.value) ? f.value.join(", ") : String(f.value)}</span>
              <button type="button" className="link" onClick={() => setForm({ ...form, filters: form.filters.filter((_, n) => n !== i) })}>Remove</button>
            </div>
          ))}
          <button type="button" className="btn main-action" disabled={busy || !form.measures.length} onClick={start} style={{ alignSelf: "flex-start" }}>Run report</button>
          {problem && <Problem text={problem} />}
        </section>
      </div>
      <section className="card">
        <h2>My reports</h2>
        <Loaded request={history}>
          {({ items }) => items.length ? (
            <ul className="list">{items.map((r) => <li key={r.id} className="entry"><span className="grow"><Link to={`/reports/${r.id}`}>{r.title}</Link><br /><span className="muted small">{when(r.created_at)}{r.saved ? ", saved" : ""}</span></span><StateBadge state={r.status} /></li>)}</ul>
          ) : <Empty title="No reports yet" />}
        </Loaded>
      </section>
    </div>
  );
}

function ReportView({ id }: { id: string }) {
  const can = useCan();
  const go = useNavigate();
  const reload = useReload();
  const report = useLoad<Report>(["report", id], `/reports/${id}`, { every: undefined });
  const working = report.data?.status === "queued" || report.data?.status === "running";
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(() => report.refetch(), 1500);
    return () => clearInterval(timer);
  }, [working, report]);
  const [exporting, setExporting] = useState<Shown | "all" | null>(null);
  const { busy, problem, run } = useTask();
  const item = report.data;
  return (
    <Loaded request={report} height={400}>
      {() => item && (
        <>
          <PageHead title={item.title} sub={<>{item.status === "ready" ? `Finished ${when(item.finished_at)}` : item.message || "The report is being made"} . {periodText(item.form.period)}</>}>
            <Link className="btn" to="/reports">New report</Link>
            {item.status === "ready" && <button type="button" className="btn" disabled={busy} onClick={() => run(async () => { await api.patch(`/reports/${id}`, { saved: !item.saved }); await reload("report", "reports"); })}>{item.saved ? "Saved" : "Save"}</button>}
            {working && <button type="button" className="btn" onClick={() => run(async () => { await api.post(`/reports/${id}/cancel`); await report.refetch(); })}>Cancel</button>}
            {item.status === "ready" && can("dashboards.create") && <button type="button" className="btn outline" disabled={busy} onClick={() => run(async () => { const made = await api.post<{ id: string }>(`/reports/${id}/dashboard`, {}); await reload("dashboards"); go(`/dashboards/${made.id}?draft=1`); })}>Add to a dashboard</button>}
            {item.status === "ready" && <button type="button" className="btn main-action" onClick={() => setExporting("all")}>Export</button>}
          </PageHead>
          {item.status === "failed" && <Problem text={item.message || "The report could not be made."} />}
          {working && <p className="note" role="status">Reading the data. This page updates when the report is ready.</p>}
          {item.content && <>
            {item.content.summary.sentences.length > 0 && <section className="card insights" style={{ marginBottom: 4 }}><h2>Summary</h2><p className="muted small">{item.content.summary.engine === "built-in rules" ? "Written by built-in rules" : "Written by AI"}</p>{item.content.summary.sentences.map((s) => <p key={s}>{s}</p>)}</section>}
            <TileGrid tiles={item.content.tiles} onExport={setExporting} />
          </>}
          {problem && <Problem text={problem} />}
          {exporting && item.content && <ExportDialog title={exporting === "all" ? item.title : exporting.title} filters={[periodText(item.form.period)]} summary={exporting === "all" ? item.content.summary : null} tiles={exporting === "all" ? item.content.tiles.map((t) => ({ title: t.title, chart: t.chart, plan: t.plan, options: t.options })) : [exporting]} onClose={() => setExporting(null)} />}
        </>
      )}
    </Loaded>
  );
}

interface Schedule {
  id: string;
  name: string;
  object_type: string;
  object_id: string;
  frequency: string;
  at_time: string;
  weekday: number;
  day_of_month: number;
  format: string;
  recipients: string[];
  enabled: boolean;
  next_run_at: string | null;
  last_run_at: string | null;
  last_result: string;
}

function Schedules({ preselect }: { preselect: string }) {
  const list = useLoad<{ items: Schedule[] }>(["schedules"], "/schedules");
  const reload = useReload();
  const toast = useToast();
  const [open, setOpen] = useState(preselect !== "");
  const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  return (
    <>
      <div className="row" style={{ marginBottom: 16 }}><button type="button" className="btn main-action push" onClick={() => setOpen(true)}>New schedule</button></div>
      <Loaded request={list}>
        {({ items }) => items.length ? (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Name</th><th>When</th><th>Format</th><th>Recipients</th><th>Next run</th><th /></tr></thead>
              <tbody>{items.map((s) => (
                <tr key={s.id}>
                  <th scope="row">{s.name}<br /><span className="muted small">{s.object_type === "dashboard" ? "Dashboard" : "Report"}</span></th>
                  <td>{s.frequency === "daily" ? `Every day at ${s.at_time}` : s.frequency === "weekly" ? `Every ${days[s.weekday]} at ${s.at_time}` : `Day ${s.day_of_month} of each month at ${s.at_time}`}</td>
                  <td>{s.format.toUpperCase()}</td>
                  <td>{s.recipients.filter(Boolean).join(", ")}</td>
                  <td>{when(s.next_run_at)}{s.last_result && <><br /><span className="muted small">{s.last_result}</span></>}</td>
                  <td className="nowrap">
                    <button type="button" className="link" onClick={async () => { await api.post(`/schedules/${s.id}/run`); toast("The delivery is being made"); }}>Send now</button>
                    {" "}
                    <button type="button" className="link" onClick={async () => { await api.remove(`/schedules/${s.id}`); await reload("schedules"); }}>Delete</button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <Empty title="No schedules yet">Send a finished report or a published dashboard on a regular day.</Empty>}
      </Loaded>
      {open && <ScheduleForm preselect={preselect} onClose={() => setOpen(false)} />}
    </>
  );
}

function ScheduleForm({ preselect, onClose }: { preselect: string; onClose: () => void }) {
  const people = usePeople();
  const boards = useLoad<{ items: { id: string; name: string; published_version: number | null }[] }>(["dashboards"], "/dashboards?limit=200");
  const reports = useLoad<{ items: Report[] }>(["reports"], "/reports");
  const reload = useReload();
  const toast = useToast();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({
    name: "", object_type: preselect ? "dashboard" : "report", object_id: preselect, frequency: "weekly", at_time: "07:00",
    weekday: 0, day_of_month: 1, format: "pdf", recipient_ids: [] as string[],
  });
  const sources = form.object_type === "dashboard"
    ? (boards.data?.items ?? []).filter((b) => b.published_version).map((b) => ({ value: b.id, label: b.name }))
    : (reports.data?.items ?? []).filter((r) => r.status === "ready").map((r) => ({ value: r.id, label: r.title }));
  const save = () => run(async () => {
    await api.post("/schedules", form);
    await reload("schedules");
    toast("Schedule saved");
    onClose();
  });
  return (
    <Dialog title="New schedule" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !form.name.trim() || !form.object_id || !form.recipient_ids.length} onClick={save}>Save schedule</button>}>
      <Field label="Name"><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
      <div className="cols two">
        <Field label="Send"><Select value={form.object_type} onChange={(object_type) => setForm({ ...form, object_type, object_id: "" })} options={[{ value: "report", label: "A report" }, { value: "dashboard", label: "A dashboard" }]} /></Field>
        <Field label={form.object_type === "dashboard" ? "Dashboard" : "Report"}><Select value={form.object_id} onChange={(object_id) => setForm({ ...form, object_id })} empty="Choose" options={sources} /></Field>
        <Field label="How often"><Select value={form.frequency} onChange={(frequency) => setForm({ ...form, frequency })} options={[{ value: "daily", label: "Every day" }, { value: "weekly", label: "Every week" }, { value: "monthly", label: "Every month" }]} /></Field>
        <Field label="Time"><input type="time" value={form.at_time} onChange={(e) => setForm({ ...form, at_time: e.target.value })} /></Field>
        {form.frequency === "weekly" && <Field label="Day"><Select value={String(form.weekday)} onChange={(v) => setForm({ ...form, weekday: Number(v) })} options={["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"].map((d, i) => ({ value: String(i), label: d }))} /></Field>}
        {form.frequency === "monthly" && <Field label="Day of the month"><input type="number" min={1} max={31} value={form.day_of_month} onChange={(e) => setForm({ ...form, day_of_month: Number(e.target.value) })} /></Field>}
        <Field label="Format"><Select value={form.format} onChange={(format) => setForm({ ...form, format })} options={[{ value: "pdf", label: "PDF" }, { value: "pptx", label: "PowerPoint" }, { value: "xlsx", label: "Excel" }]} /></Field>
      </div>
      <Field label="Recipients"><MultiPick value={form.recipient_ids} onChange={(recipient_ids) => setForm({ ...form, recipient_ids })} all="Choose people" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
      <p className="muted">Each person receives the file with their own data access.</p>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}
