import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api, query } from "../lib/api";
import { when } from "../lib/format";
import { useCan, useCatalog, useLoad, useMe, usePeople, useReload } from "../lib/hooks";
import type { Dataset, DatasetField, Mapping, Term, UsedBy, Version } from "../lib/types";
import { DomainInput } from "../ui/inputs";
import { StateBadge } from "../ui/status";
import { Check, Confirm, Dialog, Empty, Field, Loaded, PageHead, Problem, Select, Tabs, useTask, useToast } from "../ui/ui";
import { Changes, UsedByList } from "./parts";

const AGGREGATIONS = [
  ["sum", "Sum"], ["avg", "Average"], ["min", "Lowest"], ["max", "Highest"], ["count", "Count"],
  ["count_distinct", "Count of different values"], ["avg_over_time", "Average over time"],
];
const SENSITIVITIES = ["public", "internal", "personal", "restricted"];
const FORMATS = [["csv", "CSV"], ["xlsx", "Excel"], ["json", "JSON"]] as const;
type Tab = "terms" | "technical" | "approvals";

function Formats({ path, template = false }: { path: string; template?: boolean }) {
  return (
    <span className="row" style={{ gap: 8 }}>
      {FORMATS.map(([format, label]) => (
        <a key={format} href={`${path}?format=${format}${template ? "&template=true" : ""}`}>{label}</a>
      ))}
    </span>
  );
}

export function Glossary() {
  const can = useCan();
  const [params, setParams] = useSearchParams();
  const asked = params.get("tab");
  const tab: Tab = asked === "technical" || asked === "approvals" ? asked : "terms";
  const tabs: [string, string][] = [["terms", "Business terms"], ["technical", "Technical glossary"], ...(can("definitions.approve") ? [["approvals", "Approvals"] as [string, string]] : [])];
  return (
    <>
      <PageHead title="Glossary" sub="What each number and breakdown means, and which field holds it" />
      <Tabs label="Glossary" value={tab} onChange={(value) => setParams(value === "terms" ? {} : { tab: value })} tabs={tabs} />
      {tab === "terms" && <Terms />}
      {tab === "technical" && <Technical />}
      {tab === "approvals" && <Approvals />}
    </>
  );
}

function Terms() {
  const can = useCan();
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState("");
  const [state, setState] = useState("");
  const [kind, setKind] = useState("");
  const terms = useLoad<{ items: Term[] }>(["terms", q, state, kind], `/terms${query({ q, state, kind, limit: 200 })}`);
  const [edit, setEdit] = useState<Term | "new" | null>(null);
  const [dialog, setDialog] = useState("");
  const open = params.get("term");
  const mayUpload = can("glossary.edit") || can("platform.manage");
  return (
    <>
      <div className="card filters" style={{ marginBottom: 16 }}>
        <Field label="Find"><input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, synonym or field" /></Field>
        <Field label="State"><Select value={state} onChange={setState} empty="Any state" options={[{ value: "approved", label: "Approved" }, { value: "draft", label: "Draft" }, { value: "in_review", label: "In review" }]} /></Field>
        <Field label="Type"><Select value={kind} onChange={setKind} empty="Measures and breakdowns" options={[{ value: "measure", label: "Measures" }, { value: "dimension", label: "Breakdowns" }]} /></Field>
        <div className="row push" style={{ minHeight: 40 }}>
          <span className="muted small">Download</span>
          <Formats path="/api/v1/terms/export" />
          <span className="muted small">Template</span>
          <Formats path="/api/v1/terms/export" template />
          {mayUpload && <button type="button" className="btn small" onClick={() => setDialog("import")}>Upload</button>}
          {can("glossary.edit") && <button type="button" className="btn small" onClick={() => setDialog("suggest")}>Suggest from data</button>}
          {can("glossary.suggest") && <button type="button" className="btn main-action small" onClick={() => setEdit("new")}>New term</button>}
        </div>
      </div>
      <Loaded request={terms} height={320}>
        {({ items }) => items.length ? (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Term</th><th>Type</th><th>Domain</th><th>Definition</th><th>State</th></tr></thead>
              <tbody>{items.map((t) => (
                <tr key={t.key}>
                  <th scope="row"><button type="button" className="cell-button" onClick={() => setParams({ term: t.key })}>{t.name}</button></th>
                  <td>{t.kind === "measure" ? "Measure" : "Breakdown"}</td>
                  <td>{t.domain || "Not set"}</td>
                  <td>{t.definition}</td>
                  <td><StateBadge state={t.state} /></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <Empty title="No terms match">Try other words, or add a term.</Empty>}
      </Loaded>
      {open && <TermDrawer itemKey={open} onClose={() => setParams({})} onEdit={(term) => { setEdit(term); setParams({}); }} />}
      {edit && <TermForm start={edit === "new" ? undefined : edit} onClose={() => setEdit(null)} />}
      {dialog === "import" && <ImportDialog title="Upload business terms" endpoint="/terms/import" template="/api/v1/terms/export" saved="drafts" reload="terms" onClose={() => setDialog("")} />}
      {dialog === "suggest" && <SuggestDialog onClose={() => setDialog("")} />}
    </>
  );
}

interface FullTerm extends Term {
  pending: Term | null;
  versions: Version[];
  used_by: UsedBy;
}

function TermDrawer({ itemKey, onClose, onEdit }: { itemKey: string; onClose: () => void; onEdit: (term: Term) => void }) {
  const me = useMe();
  const can = useCan();
  const reload = useReload();
  const toast = useToast();
  const people = usePeople();
  const request = useLoad<FullTerm>(["term", itemKey], `/terms/${itemKey}`);
  const { busy, problem, run } = useTask();
  const [ask, setAsk] = useState(false);
  const term = request.data;
  const newest = term?.pending ?? term;
  const mine = newest?.state === "draft" && newest.created_by === me.id;
  const mayChange = can("glossary.edit") || mine;
  const act = (work: () => Promise<unknown>, done: string) => run(async () => {
    await work();
    await reload("term", "terms", "approvals", "catalog");
    toast(done);
  });
  return (
    <Dialog title={term?.name ?? "Term"} size="drawer" onClose={onClose} foot={term && mayChange && (
      newest!.state === "in_review"
        ? <button type="button" className="btn" disabled={busy} onClick={() => act(() => api.post(`/terms/${itemKey}/withdraw`), "Withdrawn from review")}>Withdraw</button>
        : <>
            <button type="button" className="btn" onClick={() => onEdit(newest!)}>Edit</button>
            <button type="button" className="btn main-action" disabled={busy || newest!.state !== "draft"} onClick={() => act(() => api.post(`/terms/${itemKey}/submit`), "Sent for approval")}>Submit for approval</button>
          </>
    )}>
      <Loaded request={request}>
        {(item) => {
          const shown = item.pending ?? item;
          return (
            <div className="stack">
              {item.pending && <div className="note">Version {item.pending.version} is {item.pending.state === "in_review" ? "waiting for approval" : "a draft"}. The approved version stays in use.</div>}
              <p>{shown.definition}</p>
              <dl className="facts">
                <dt>Type</dt><dd>{shown.kind === "measure" ? "Measure" : "Breakdown"}</dd>
                <dt>Domain</dt><dd>{shown.domain || "Not set"}</dd>
                <dt>Owner</dt><dd>{people.data?.items.find((p) => p.id === shown.owner_id)?.name ?? "Not set"}</dd>
                {shown.kind === "measure" && <><dt>Aggregation</dt><dd>{AGGREGATIONS.find(([v]) => v === shown.aggregation)?.[1] ?? "Not set"}</dd><dt>Unit</dt><dd>{shown.unit || "Not set"}</dd></>}
                {shown.kind === "dimension" && shown.parent_slug && <><dt>Inside</dt><dd>{shown.parent_slug.replaceAll("_", " ")}</dd></>}
                <dt>Also called</dt><dd>{shown.synonyms.join(", ") || "Nothing else"}</dd>
                <dt>Examples</dt><dd>{shown.examples || "None"}</dd>
                <dt>State</dt><dd><StateBadge state={shown.state} />, version {item.version}</dd>
              </dl>
              <h3>Source fields</h3>
              {shown.mappings.length ? (
                <ul className="list">{shown.mappings.map((m) => <li key={m.field_id} className="entry"><span className="grow">{m.dataset_label ?? m.dataset}: {m.field_label ?? m.field}</span>{m.preferred && <span className="badge blue">Preferred</span>}</li>)}</ul>
              ) : <p className="muted">No field is mapped yet.</p>}
              {item.pending && <><h3>Changes in version {item.pending.version}</h3><Changes changes={item.versions.find((v) => v.version === item.pending!.version)?.changes ?? []} /></>}
              <h3>Used by</h3>
              <UsedByList used={item.used_by} />
              <h3>History</h3>
              <ul className="list">{item.versions.map((v) => (
                <li key={v.id} className="entry">
                  <span className="grow">Version {v.version}<br /><span className="muted small">{v.author || "Not known"}, {when(v.created_at)}{v.approver ? `. Approved by ${v.approver}` : ""}</span></span>
                  <StateBadge state={v.state} />
                  {can("glossary.edit") && v.state === "retired" && shown.state === "approved" && <button type="button" className="link" disabled={busy} onClick={() => act(() => api.post(`/terms/${itemKey}/restore/${v.version}`), "Copied to a new draft")}>Copy</button>}
                </li>
              ))}</ul>
              {mayChange && <button type="button" className="link" style={{ alignSelf: "flex-start" }} onClick={() => setAsk(true)}>{newest!.state === "draft" ? "Delete this draft" : "Retire this term"}</button>}
              {problem && <Problem text={problem} />}
            </div>
          );
        }}
      </Loaded>
      {ask && term && <Confirm title={newest!.state === "draft" ? "Delete this draft?" : `Retire ${term.name}?`} text={newest!.state === "draft" ? "The draft is removed." : "This works only when nothing uses the term."} action={newest!.state === "draft" ? "Delete draft" : "Retire"} danger onClose={() => setAsk(false)}
        onConfirm={async () => { await api.remove(`/terms/${itemKey}`); setAsk(false); await reload("terms", "catalog"); onClose(); }} />}
    </Dialog>
  );
}

function TermForm({ start, onClose }: { start?: Term; onClose: () => void }) {
  const can = useCan();
  const reload = useReload();
  const toast = useToast();
  const people = usePeople();
  const catalog = useCatalog();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({
    name: start?.name ?? "", kind: start?.kind ?? "measure", definition: start?.definition ?? "", domain: start?.domain ?? "",
    owner_id: start?.owner_id ?? "", synonyms: start?.synonyms.join(", ") ?? "", examples: start?.examples ?? "",
    aggregation: start?.aggregation ?? "sum", unit: start?.unit || "number", parent_slug: start?.parent_slug ?? "",
  });
  const [maps, setMaps] = useState<Mapping[]>(start?.mappings ?? []);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [dataset, setDataset] = useState("");
  const [fields, setFields] = useState<DatasetField[]>([]);
  useEffect(() => {
    if (!can("glossary.edit")) return;
    api.get<{ items: Dataset[] }>("/datasets").then((data) => { setDatasets(data.items); setDataset(data.items[0]?.id ?? ""); }, () => {});
  }, [can]);
  useEffect(() => {
    if (!dataset) return;
    api.get<Dataset>(`/datasets/${dataset}`).then((data) => setFields(data.fields ?? []), () => setFields([]));
  }, [dataset]);
  const set = (patch: Partial<typeof form>) => setForm((old) => ({ ...old, ...patch }));
  const save = () => run(async () => {
    const body = {
      name: form.name, kind: form.kind, definition: form.definition, domain: form.domain, owner_id: form.owner_id || null,
      synonyms: form.synonyms.split(",").map((s) => s.trim()).filter(Boolean), examples: form.examples,
      aggregation: form.kind === "measure" ? form.aggregation : null, unit: form.kind === "measure" ? form.unit : "",
      parent_slug: form.kind === "dimension" ? form.parent_slug || null : null,
      mappings: can("glossary.edit") ? maps.map((m) => ({ field_id: m.field_id, preferred: m.preferred })) : null,
    };
    const saved = start ? await api.put<Term & { duplicates?: string[] }>(`/terms/${start.key}`, body, start.row_version) : await api.post<Term & { duplicates?: string[] }>("/terms", body);
    await reload("terms", "term", "catalog");
    toast(saved.duplicates?.length ? `Saved. Similar names: ${saved.duplicates.join(", ")}` : "Term saved as a draft");
    onClose();
  });
  return (
    <Dialog title={start ? `Edit ${start.name}` : "New term"} size="wide" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !form.name.trim() || !form.definition.trim() || !form.domain.trim()} onClick={save}>Save draft</button>}>
      <div className="cols two">
        <Field label="Name"><input value={form.name} maxLength={200} onChange={(e) => set({ name: e.target.value })} /></Field>
        <Field label="Type"><Select value={form.kind} onChange={(kind) => set({ kind: kind as "measure" })} options={[{ value: "measure", label: "Measure" }, { value: "dimension", label: "Breakdown" }]} /></Field>
      </div>
      <Field label="Definition"><textarea value={form.definition} onChange={(e) => set({ definition: e.target.value })} /></Field>
      <div className="cols two">
        <Field label="Domain"><DomainInput value={form.domain} onChange={(domain) => set({ domain })} /></Field>
        <Field label="Owner"><Select value={form.owner_id} onChange={(owner_id) => set({ owner_id })} empty="Me" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
      </div>
      {form.kind === "measure" ? (
        <div className="cols two">
          <Field label="Aggregation"><Select value={form.aggregation} onChange={(aggregation) => set({ aggregation })} options={AGGREGATIONS.map(([value, label]) => ({ value, label }))} /></Field>
          <Field label="Unit"><Select value={form.unit} onChange={(unit) => set({ unit })} options={["percent", "number", "currency", "hours", "days", "ratio"].map((u) => ({ value: u, label: u[0].toUpperCase() + u.slice(1) }))} /></Field>
        </div>
      ) : (
        <Field label="Inside a parent breakdown"><Select value={form.parent_slug} onChange={(parent_slug) => set({ parent_slug })} empty="None" options={(catalog.data?.dimensions ?? []).filter((d) => d.slug !== start?.slug).map((d) => ({ value: d.slug, label: d.name }))} /></Field>
      )}
      <Field label="Also called" hint="Separated by commas"><input value={form.synonyms} onChange={(e) => set({ synonyms: e.target.value })} /></Field>
      <Field label="Examples"><input value={form.examples} onChange={(e) => set({ examples: e.target.value })} /></Field>
      {can("glossary.edit") && (
        <div className="stack tight">
          <h3>Mapped fields</h3>
          {maps.map((m) => (
            <div key={m.field_id} className="row">
              <span className="grow">{m.dataset_label ?? "Field"}: {m.field_label ?? m.field ?? m.field_id}</span>
              <Check checked={m.preferred} onChange={(preferred) => setMaps(maps.map((x) => ({ ...x, preferred: x.field_id === m.field_id ? preferred : preferred ? false : x.preferred })))}>Preferred</Check>
              <button type="button" className="icon" aria-label="Remove mapping" onClick={() => setMaps(maps.filter((x) => x.field_id !== m.field_id))}>✕</button>
            </div>
          ))}
          <div className="row">
            <div className="grow"><Select aria-label="Dataset" value={dataset} onChange={setDataset} options={datasets.map((d) => ({ value: d.id, label: d.label }))} /></div>
            <div className="grow">
              <Select aria-label="Field" value="" empty="Add a field" onChange={(id) => {
                const field = fields.find((f) => f.id === id);
                if (field && !maps.some((m) => m.field_id === id)) setMaps([...maps, { field_id: id, preferred: maps.length === 0, field: field.path, field_label: field.label, dataset_label: datasets.find((d) => d.id === dataset)?.label }]);
              }} options={fields.filter((f) => !f.removed).map((f) => ({ value: f.id, label: f.label }))} />
            </div>
          </div>
        </div>
      )}
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function ImportDialog({ title, endpoint, template, saved, reload: reloadKey, onClose }: { title: string; endpoint: string; template: string; saved: string; reload: string; onClose: () => void }) {
  const reload = useReload();
  const toast = useToast();
  const { busy, problem, run } = useTask();
  const [rows, setRows] = useState<{ row: number; changes?: boolean; values: { name: string }; errors: string[] }[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const send = (save: boolean) => run(async () => {
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    const found = await api.post<{ rows: typeof rows; created: number }>(`${endpoint}?save=${save}`, body);
    if (save) {
      await reload(reloadKey, "dataset", "datasets");
      toast(`${found.created} ${saved} saved`);
      onClose();
    } else setRows(found.rows);
  });
  const good = rows?.filter((r) => !r.errors.length && r.changes !== false).length ?? 0;
  return (
    <Dialog title={title} size="wide" onClose={onClose} foot={<>
      <button type="button" className="btn" disabled={busy || !file} onClick={() => send(false)}>Check the file</button>
      <button type="button" className="btn main-action" disabled={busy || !rows || !good} onClick={() => send(true)}>Save {good} {saved}</button>
    </>}>
      <p>Download a template, fill it in, then upload the file. CSV, Excel and JSON use the same columns.</p>
      <div className="row"><span className="muted small">Template</span><Formats path={template} template /></div>
      <Field label="CSV, Excel or JSON file"><input type="file" accept=".csv,.xlsx,.json,text/csv,application/json,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setRows(null); }} /></Field>
      {rows && (
        <table className="data">
          <thead><tr><th>Row</th><th>Name</th><th>Result</th></tr></thead>
          <tbody>{rows.map((r) => <tr key={r.row}><td>{r.row}</td><td>{r.values.name}</td><td>{r.errors.length ? r.errors.join(". ") : r.changes === false ? "No change" : "Ready"}</td></tr>)}</tbody>
        </table>
      )}
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function SuggestDialog({ onClose }: { onClose: () => void }) {
  const reload = useReload();
  const toast = useToast();
  const datasets = useLoad<{ items: Dataset[] }>(["datasets"], "/datasets");
  const [dataset, setDataset] = useState("");
  const [domain, setDomain] = useState("");
  const { busy, problem, run } = useTask();
  const suggest = () => run(async () => {
    const found = await api.post<{ items: Term[] }>("/terms/suggestions", { dataset_id: dataset, field_ids: [], domain });
    await reload("terms");
    toast(found.items.length ? `${found.items.length} draft terms suggested` : "No new terms were suggested");
    onClose();
  });
  return (
    <Dialog title="Suggest terms from data" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !dataset || !domain.trim()} onClick={suggest}>{busy ? "Reading the fields" : "Suggest terms"}</button>}>
      <p>BIHive drafts terms from field names. Nothing is approved until a Data Steward checks it. Personal fields are left out unless you map them by hand.</p>
      <Field label="Dataset"><Select value={dataset} onChange={setDataset} empty="Choose a dataset" options={(datasets.data?.items ?? []).map((d) => ({ value: d.id, label: d.label }))} /></Field>
      <Field label="Domain"><DomainInput value={domain} onChange={setDomain} /></Field>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function Technical() {
  const can = useCan();
  const datasets = useLoad<{ items: Dataset[] }>(["datasets"], "/datasets");
  const [chosen, setChosen] = useState("");
  const [upload, setUpload] = useState(false);
  const id = chosen || datasets.data?.items[0]?.id || "";
  const detail = useLoad<Dataset>(["dataset", id], `/datasets/${id}`, { enabled: id !== "" });
  const mayUpload = can("glossary.edit") || can("platform.manage");
  return (
    <>
      <div className="card filters" style={{ marginBottom: 16 }}>
        <div className="row" style={{ minHeight: 40 }}>
          <span className="muted small">Download</span>
          <Formats path="/api/v1/datasets/export" />
          <span className="muted small">Template</span>
          <Formats path="/api/v1/datasets/export" template />
          {mayUpload && <button type="button" className="btn small" onClick={() => setUpload(true)}>Upload</button>}
        </div>
      </div>
      <Loaded request={datasets} height={300}>
      {({ items }) => !items.length ? <Empty title="No datasets yet">A Platform Admin selects datasets on the Connections page.</Empty> : (
        <div className="cols side-list">
          <nav className="card" aria-label="Datasets">
            {items.map((d) => <button key={d.id} type="button" className="item" aria-current={d.id === id} onClick={() => setChosen(d.id)} style={{ width: "100%", textAlign: "left", background: d.id === id ? "var(--pale)" : "none", border: 0, padding: "9px 10px", borderRadius: 5 }}>{d.label}<br /><span className="muted small">{d.connection}</span></button>)}
          </nav>
          <Loaded request={detail} height={300}>{(data) => <DatasetPanel key={data.id} data={data} editable={can("glossary.edit") || can("platform.manage")} steward={can("glossary.edit")} all={items} />}</Loaded>
        </div>
      )}
      </Loaded>
      {upload && <ImportDialog title="Upload technical glossary" endpoint="/datasets/import" template="/api/v1/datasets/export" saved="changes" reload="datasets" onClose={() => setUpload(false)} />}
    </>
  );
}

function DatasetPanel({ data, editable, steward, all }: { data: Dataset; editable: boolean; steward: boolean; all: Dataset[] }) {
  const reload = useReload();
  const toast = useToast();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState(data);
  const [join, setJoin] = useState(false);
  const save = () => run(async () => {
    await api.put(`/datasets/${data.id}`, {
      label: form.label, description: form.description, sensitivity: form.sensitivity, time_field_path: form.time_field_path,
      export_allowed: form.export_allowed, expected_refresh_hours: form.expected_refresh_hours,
    }, data.row_version);
    await reload("dataset", "datasets");
    toast("Dataset saved");
  });
  const dateFields = (data.fields ?? []).filter((f) => !f.removed && (f.data_type === "date" || f.data_type === "datetime"));
  return (
    <div className="stack">
      <section className="card stack">
        <div className="row between"><h2>{data.label}</h2><span className="muted small">{data.path}</span></div>
        <p className="muted">{data.profile ? `${data.profile.row_count.toLocaleString("en-US")} rows${data.profile.sampled ? ", from a sample" : ""}. ` : ""}Last refresh {when(data.last_refresh_at)}</p>
        {data.profile?.warnings.map((w) => <p key={w} className="note watch">{w}</p>)}
        <div className="cols two">
          <Field label="Name"><input value={form.label} disabled={!steward} onChange={(e) => setForm({ ...form, label: e.target.value })} /></Field>
          <Field label="Sensitivity"><Select value={form.sensitivity} disabled={!editable} onChange={(sensitivity) => setForm({ ...form, sensitivity })} options={SENSITIVITIES.map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) }))} /></Field>
          <Field label="Date field"><Select value={form.time_field_path ?? ""} disabled={!steward} empty="No date field" onChange={(time_field_path) => setForm({ ...form, time_field_path: time_field_path || null })} options={dateFields.map((f) => ({ value: f.path, label: f.label }))} /></Field>
          <Field label="Refresh expected every (hours)"><input type="number" min={1} value={form.expected_refresh_hours} disabled={!editable} onChange={(e) => setForm({ ...form, expected_refresh_hours: Number(e.target.value) })} /></Field>
        </div>
        <Field label="Description"><textarea value={form.description} disabled={!steward} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
        <Check checked={form.export_allowed} disabled={!editable} onChange={(export_allowed) => setForm({ ...form, export_allowed })}>People may export rows from this dataset</Check>
        {editable && <button type="button" className="btn main-action" disabled={busy} onClick={save} style={{ alignSelf: "flex-start" }}>Save dataset</button>}
        {problem && <Problem text={problem} />}
      </section>
      <section className="card scroll" style={{ padding: 0 }}>
        <table className="data">
          <thead><tr><th>Field</th><th>Type</th><th>Description</th><th>Sensitivity</th><th className="num">Empty</th></tr></thead>
          <tbody>{(data.fields ?? []).filter((f) => !f.removed).map((f) => <FieldRow key={f.id} field={f} datasetId={data.id} steward={steward} admin={editable} />)}</tbody>
        </table>
      </section>
      <section className="card">
        <div className="row between"><h2>Joins</h2>{steward && <button type="button" className="btn small" onClick={() => setJoin(true)}>Add a join</button>}</div>
        {(data.joins ?? []).length ? (
          <ul className="list">{(data.joins ?? []).map((j) => (
            <li key={j.id} className="entry">
              <span className="grow">{all.find((d) => d.id === j.left_dataset_id)?.label} to {all.find((d) => d.id === j.right_dataset_id)?.label}: {j.keys.map(([a, b]) => `${a} = ${b}`).join(", ")}</span>
              {steward && <button type="button" className="link" onClick={async () => { await api.remove(`/joins/${j.id}`); await reload("dataset"); }}>Remove</button>}
            </li>
          ))}</ul>
        ) : <p className="muted">No joins. A breakdown in another dataset of the same source needs a join.</p>}
      </section>
      {join && <JoinDialog left={data} all={all} onClose={() => setJoin(false)} />}
    </div>
  );
}

function FieldRow({ field, datasetId, steward, admin }: { field: DatasetField; datasetId: string; steward: boolean; admin: boolean }) {
  const reload = useReload();
  const [label, setLabel] = useState(field.label);
  const save = async (changes: Record<string, string>) => {
    await api.put(`/fields/${field.id}`, changes, field.row_version);
    await reload("dataset");
    void datasetId;
  };
  return (
    <tr>
      <th scope="row">{steward ? <input aria-label={`Name of ${field.path}`} value={label} onBlur={() => label !== field.label && save({ label })} onChange={(e) => setLabel(e.target.value)} /> : field.label}<br /><span className="muted small">{field.path}</span></th>
      <td>{field.data_type}</td>
      <td>{field.description || <span className="muted">None</span>}</td>
      <td>{admin ? <Select aria-label={`Sensitivity of ${field.label}`} value={field.sensitivity} onChange={(sensitivity) => save({ sensitivity })} options={SENSITIVITIES.map((s) => ({ value: s, label: s }))} /> : field.sensitivity}</td>
      <td className="num">{field.profile ? `${Math.round(field.profile.null_rate * 100)}%` : "Unknown"}</td>
    </tr>
  );
}

function JoinDialog({ left, all, onClose }: { left: Dataset; all: Dataset[]; onClose: () => void }) {
  const reload = useReload();
  const toast = useToast();
  const others = all.filter((d) => d.connection_id === left.connection_id && d.id !== left.id);
  const [right, setRight] = useState(others[0]?.id ?? "");
  const [leftKey, setLeftKey] = useState("");
  const [rightKey, setRightKey] = useState("");
  const other = useLoad<Dataset>(["dataset", right], `/datasets/${right}`, { enabled: right !== "" });
  const { busy, problem, run } = useTask();
  const save = () => run(async () => {
    await api.post("/joins", { left_dataset_id: left.id, right_dataset_id: right, keys: [[leftKey, rightKey]], cardinality: "many_to_one" });
    await reload("dataset");
    toast("Join saved");
    onClose();
  });
  return (
    <Dialog title={`Join ${left.label}`} onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !leftKey || !rightKey} onClick={save}>Save join</button>}>
      <Field label="Other dataset"><Select value={right} onChange={setRight} options={others.map((d) => ({ value: d.id, label: d.label }))} /></Field>
      <div className="cols two">
        <Field label={`Field in ${left.label}`}><Select value={leftKey} onChange={setLeftKey} empty="Choose" options={(left.fields ?? []).filter((f) => !f.removed).map((f) => ({ value: f.path, label: f.label }))} /></Field>
        <Field label="Field in the other dataset"><Select value={rightKey} onChange={setRightKey} empty="Choose" options={(other.data?.fields ?? []).filter((f) => !f.removed).map((f) => ({ value: f.path, label: f.label }))} /></Field>
      </div>
      <p className="muted">Many rows in {left.label} match one row in the other dataset.</p>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

interface Approval {
  id: string;
  type: string;
  title: string;
  requested_by: string;
  requested_at: string;
  own: boolean;
  can_decide: boolean;
  changes: Version["changes"];
  item: { unit?: string; definition?: string; formula_text?: string };
}

function Approvals() {
  const list = useLoad<{ items: Approval[] }>(["approvals"], "/approvals");
  return (
    <Loaded request={list} height={240}>
      {({ items }) => items.length ? <div className="stack">{items.map((item) => <ApprovalCard key={item.id} item={item} />)}</div> : <Empty title="Nothing is waiting for approval" />}
    </Loaded>
  );
}

function ApprovalCard({ item }: { item: Approval }) {
  const reload = useReload();
  const toast = useToast();
  const [note, setNote] = useState("");
  const { busy, problem, run } = useTask();
  const decide = (approve: boolean) => run(async () => {
    await api.post(`/approvals/${item.id}/decision`, { approve, note });
    await reload("approvals", "terms", "indicators", "catalog");
    toast(approve ? "Approved" : "Sent back");
  });
  return (
    <section className="card stack tight">
      <div className="row between"><h2>{item.title}</h2><span className="muted small">{item.type === "term" ? "Term" : "Indicator"}, asked by {item.requested_by}, {when(item.requested_at)}</span></div>
      {item.item.definition && <p>{item.item.definition}</p>}
      {item.item.formula_text && <p><span className="muted">Formula: </span>{item.item.formula_text}</p>}
      <Changes changes={item.changes} unit={item.item.unit} />
      {item.own ? <p className="note">You asked for this change, so someone else must decide it.</p> : item.can_decide ? (
        <>
          <Field label="Note (needed when you send it back)"><input value={note} onChange={(e) => setNote(e.target.value)} /></Field>
          <div className="row">
            <button type="button" className="btn main-action" disabled={busy} onClick={() => decide(true)}>Approve</button>
            <button type="button" className="btn" disabled={busy || !note.trim()} onClick={() => decide(false)}>Send back</button>
          </div>
        </>
      ) : <p className="muted">A Data Steward decides this.</p>}
      {problem && <Problem text={problem} />}
      <Link to={item.type === "term" ? `/glossary?term=${""}` : "/indicators"} className="small" hidden>Open</Link>
    </section>
  );
}
