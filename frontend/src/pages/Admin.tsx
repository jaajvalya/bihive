import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../lib/api";
import { when } from "../lib/format";
import { useLoad, useMe, useReload } from "../lib/hooks";
import type { Dataset } from "../lib/types";
import { Check, Dialog, Field, Loaded, MultiPick, PageHead, Problem, Select, Tabs, useTask, useToast } from "../ui/ui";

const ROLES = ["Viewer", "Report Author", "Data Steward", "Platform Admin", "Auditor"];

interface User {
  id: string;
  email: string;
  display_name: string;
  job_title: string;
  attributes: Record<string, string | string[]>;
  disabled: boolean;
  last_sign_in_at: string | null;
  local_enabled: boolean;
  row_version: number;
  roles: { name: string; origin: string }[];
  group_ids: string[];
}
interface Group { id: string; name: string; description: string; entra_group_id: string | null; mapped_role: string | null; row_version: number; member_ids: string[] }
interface Policy {
  id: string; name: string; kind: string; subject_type: string; subject_id: string | null; subject: string;
  dataset_ids: string[]; condition: { term: string; op: string; value?: string[]; attribute?: string } | null;
  field_ids: string[]; enabled: boolean; row_version: number;
}

export function Admin() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "users";
  return (
    <>
      <PageHead title="Admin" sub="People, access rules and platform settings" />
      <Tabs label="Admin" value={tab} onChange={(value) => setParams({ tab: value })} tabs={[["users", "Users"], ["groups", "Groups"], ["roles", "Roles"], ["policies", "Access rules"], ["settings", "Settings"], ["ai", "AI use"], ["jobs", "Jobs"]]} />
      {tab === "users" && <Users />}
      {tab === "groups" && <Groups />}
      {tab === "roles" && <Roles />}
      {tab === "policies" && <Policies />}
      {tab === "settings" && <Settings />}
      {tab === "ai" && <AiUse />}
      {tab === "jobs" && <Jobs />}
    </>
  );
}

function Users() {
  const me = useMe();
  const client = useQueryClient();
  const list = useLoad<{ items: User[] }>(["users"], "/users");
  const groups = useLoad<{ items: Group[] }>(["groups"], "/groups");
  const [edit, setEdit] = useState<User | "new" | null>(null);
  const reload = useReload();
  const toast = useToast();
  return (
    <>
      <div className="row" style={{ marginBottom: 16 }}><button type="button" className="btn main-action push" onClick={() => setEdit("new")}>Add a user</button></div>
      <Loaded request={list}>
        {({ items }) => (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Name</th><th>Roles</th><th>Last sign-in</th><th /></tr></thead>
              <tbody>{items.map((u) => (
                <tr key={u.id}>
                  <th scope="row">{u.display_name}{u.disabled && <span className="badge plain"> Disabled</span>}<br /><span className="muted small">{u.email}</span></th>
                  <td>{u.roles.map((r) => r.name).join(", ") || "None"}</td>
                  <td>{when(u.last_sign_in_at)}</td>
                  <td className="nowrap">
                    <button type="button" className="link" onClick={() => setEdit(u)}>Edit</button>
                    {u.id !== me.id && <> · <button type="button" className="link" onClick={async () => {
                      await api.post("/me/preview", { user_id: u.id });
                      client.clear();
                      location.assign("/");
                    }}>Preview</button></>}
                    {" · "}
                    <button type="button" className="link" onClick={async () => {
                      if (u.disabled) await api.post(`/users/${u.id}/enable`);
                      else await api.post(`/users/${u.id}/disable`);
                      await reload("users");
                      toast(u.disabled ? "User enabled" : "User disabled");
                    }}>{u.disabled ? "Enable" : "Disable"}</button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Loaded>
      {edit && <UserForm start={edit === "new" ? undefined : edit} groups={groups.data?.items ?? []} people={list.data?.items ?? []} onClose={() => setEdit(null)} />}
    </>
  );
}

function UserForm({ start, groups, people, onClose }: { start?: User; groups: Group[]; people: User[]; onClose: () => void }) {
  const reload = useReload();
  const toast = useToast();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({
    email: start?.email ?? "", display_name: start?.display_name ?? "", job_title: start?.job_title ?? "",
    roles: start?.roles.map((r) => r.name) ?? ["Viewer"], group_ids: start?.group_ids ?? [],
    plant: Array.isArray(start?.attributes.plant) ? start.attributes.plant.join(", ") : String(start?.attributes.plant ?? ""),
  });
  const [password, setPassword] = useState("");
  const [enrol, setEnrol] = useState<{ secret: string; uri: string } | null>(null);
  const [handover, setHandover] = useState("");
  const save = () => run(async () => {
    const body = { email: form.email, display_name: form.display_name, job_title: form.job_title, roles: form.roles, group_ids: form.group_ids, attributes: form.plant.trim() ? { plant: form.plant.split(",").map((s) => s.trim()).filter(Boolean) } : {} };
    if (start) await api.put(`/users/${start.id}`, body, start.row_version);
    else await api.post("/users", body);
    await reload("users");
    toast("User saved");
    onClose();
  });
  return (
    <Dialog title={start ? start.display_name : "Add a user"} size="wide" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !form.email || !form.display_name} onClick={save}>Save user</button>}>
      <div className="cols two">
        <Field label="Name"><input value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} /></Field>
        <Field label="Email"><input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
      </div>
      <Field label="Job title"><input value={form.job_title} onChange={(e) => setForm({ ...form, job_title: e.target.value })} /></Field>
      <Field label="Roles"><MultiPick value={form.roles} onChange={(roles) => setForm({ ...form, roles })} all="None" options={ROLES.map((r) => ({ value: r, label: r }))} /></Field>
      <Field label="Groups"><MultiPick value={form.group_ids} onChange={(group_ids) => setForm({ ...form, group_ids })} all="None" options={groups.map((g) => ({ value: g.id, label: g.name }))} /></Field>
      <Field label="Plant attribute" hint="Used by row rules that read the person's plant. Separate several with commas."><input value={form.plant} onChange={(e) => setForm({ ...form, plant: e.target.value })} /></Field>
      {start?.roles.some((r) => r.name === "Platform Admin") && (
        <div className="stack tight">
          <h3>Emergency sign-in</h3>
          <Field label="New password, at least 14 characters"><input type="password" value={password} onChange={(e) => setPassword(e.target.value)} /></Field>
          <button type="button" className="btn" disabled={password.length < 14} onClick={async () => setEnrol(await api.post(`/users/${start.id}/local-account`, { password }))}>Set emergency account</button>
          {enrol && <p className="note">Add this key to an authenticator app: <span className="strong">{enrol.secret}</span>. It is shown once.</p>}
          {start.local_enabled && <button type="button" className="link" onClick={async () => { await api.remove(`/users/${start.id}/local-account`); toast("Emergency sign-in removed"); }}>Remove emergency sign-in</button>}
        </div>
      )}
      {start && (
        <div className="row" style={{ alignItems: "flex-end" }}>
          <div className="grow"><Field label="Give this person's dashboards and KPIs to"><Select value={handover} onChange={setHandover} empty="Choose a person" options={people.filter((p) => p.id !== start.id && !p.disabled).map((p) => ({ value: p.id, label: p.display_name }))} /></Field></div>
          <button type="button" className="btn" disabled={!handover} onClick={async () => { await api.post(`/users/${start.id}/handover`, { to_user_id: handover }); toast("Ownership moved"); }}>Hand over</button>
        </div>
      )}
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function Groups() {
  const list = useLoad<{ items: Group[] }>(["groups"], "/groups");
  const users = useLoad<{ items: User[] }>(["users"], "/users");
  const [edit, setEdit] = useState<Group | "new" | null>(null);
  return (
    <>
      <div className="row" style={{ marginBottom: 16 }}><button type="button" className="btn main-action push" onClick={() => setEdit("new")}>Add a group</button></div>
      <Loaded request={list}>
        {({ items }) => (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Group</th><th>Role from Entra</th><th className="num">Members</th><th /></tr></thead>
              <tbody>{items.map((g) => <tr key={g.id}><th scope="row">{g.name}</th><td>{g.mapped_role || "None"}</td><td className="num">{g.member_ids.length}</td><td><button type="button" className="link" onClick={() => setEdit(g)}>Edit</button></td></tr>)}</tbody>
            </table>
          </div>
        )}
      </Loaded>
      {edit && <GroupForm start={edit === "new" ? undefined : edit} users={users.data?.items ?? []} onClose={() => setEdit(null)} />}
    </>
  );
}

function GroupForm({ start, users, onClose }: { start?: Group; users: User[]; onClose: () => void }) {
  const reload = useReload();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({ name: start?.name ?? "", description: start?.description ?? "", entra_group_id: start?.entra_group_id ?? "", mapped_role: start?.mapped_role ?? "", member_ids: start?.member_ids ?? [] });
  const save = () => run(async () => {
    const body = { ...form, entra_group_id: form.entra_group_id || null, mapped_role: form.mapped_role || null };
    if (start) await api.put(`/groups/${start.id}`, body, start.row_version);
    else await api.post("/groups", body);
    await reload("groups");
    onClose();
  });
  return (
    <Dialog title={start ? start.name : "Add a group"} onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !form.name.trim()} onClick={save}>Save group</button>}>
      <Field label="Name"><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
      <Field label="Description"><input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
      <Field label="Entra group ID"><input value={form.entra_group_id} onChange={(e) => setForm({ ...form, entra_group_id: e.target.value })} /></Field>
      <Field label="Role given to members"><Select value={form.mapped_role} onChange={(mapped_role) => setForm({ ...form, mapped_role })} empty="None" options={ROLES.map((r) => ({ value: r, label: r }))} /></Field>
      <Field label="Members"><MultiPick value={form.member_ids} onChange={(member_ids) => setForm({ ...form, member_ids })} all="None" options={users.map((u) => ({ value: u.id, label: u.display_name }))} /></Field>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function Roles() {
  const roles = useLoad<{ items: { name: string; description: string; users: number; permissions: string[] }[] }>(["roles"], "/roles");
  return (
    <Loaded request={roles}>
      {({ items }) => <div className="stack">{items.map((r) => <section key={r.name} className="card"><div className="row between"><h2>{r.name}</h2><span className="muted">{r.users} people</span></div><p>{r.description}</p><p className="muted small">{r.permissions.join(", ")}</p></section>)}</div>}
    </Loaded>
  );
}

function Policies() {
  const list = useLoad<{ items: Policy[] }>(["policies"], "/policies");
  const [edit, setEdit] = useState<Policy | "new" | null>(null);
  const reload = useReload();
  return (
    <>
      <p className="muted" style={{ marginBottom: 12 }}>Row rules limit which rows a person sees. Mask rules hide a column. These rules are applied before any number is shown or sent to a model.</p>
      <div className="row" style={{ marginBottom: 16 }}><button type="button" className="btn main-action push" onClick={() => setEdit("new")}>Add a rule</button></div>
      <Loaded request={list}>
        {({ items }) => (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>Rule</th><th>Kind</th><th>Applies to</th><th>State</th><th /></tr></thead>
              <tbody>{items.map((p) => (
                <tr key={p.id}><th scope="row">{p.name}</th><td>{p.kind === "row" ? "Rows" : p.kind === "mask" ? "Hide columns" : "Show columns"}</td><td>{p.subject}</td><td>{p.enabled ? "On" : "Off"}</td>
                  <td className="nowrap"><button type="button" className="link" onClick={() => setEdit(p)}>Edit</button> · <button type="button" className="link" onClick={async () => { await api.remove(`/policies/${p.id}`); await reload("policies"); }}>Delete</button></td></tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Loaded>
      {edit && <PolicyForm start={edit === "new" ? undefined : edit} onClose={() => setEdit(null)} />}
    </>
  );
}

function PolicyForm({ start, onClose }: { start?: Policy; onClose: () => void }) {
  const users = useLoad<{ items: User[] }>(["users"], "/users");
  const groups = useLoad<{ items: Group[] }>(["groups"], "/groups");
  const datasets = useLoad<{ items: Dataset[] }>(["datasets"], "/datasets");
  const reload = useReload();
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({
    name: start?.name ?? "", kind: start?.kind ?? "row", subject_type: start?.subject_type ?? "everyone", subject_id: start?.subject_id ?? "",
    dataset_ids: start?.dataset_ids ?? [], term: start?.condition?.term ?? "plant", op: start?.condition?.op ?? "in",
    value: start?.condition?.value?.join(", ") ?? "", attribute: start?.condition?.attribute ?? "", field_ids: start?.field_ids ?? [], enabled: start?.enabled ?? true,
  });
  const [fields, setFields] = useState<{ id: string; label: string }[]>([]);
  const loadFields = async (id: string) => {
    const data = await api.get<Dataset>(`/datasets/${id}`);
    setFields((data.fields ?? []).filter((f) => !f.removed).map((f) => ({ id: f.id, label: `${data.label}: ${f.label}` })));
  };
  const save = () => run(async () => {
    const body = {
      name: form.name, kind: form.kind, subject_type: form.subject_type, subject_id: form.subject_type === "everyone" ? null : form.subject_id,
      dataset_ids: form.dataset_ids, enabled: form.enabled, field_ids: form.field_ids,
      condition: form.kind === "row" ? { term: form.term, op: form.op, ...(form.attribute ? { attribute: form.attribute } : { value: form.value.split(",").map((s) => s.trim()).filter(Boolean) }) } : null,
    };
    if (start) await api.put(`/policies/${start.id}`, body, start.row_version);
    else await api.post("/policies", body);
    await reload("policies");
    onClose();
  });
  return (
    <Dialog title={start ? start.name : "Add a rule"} size="wide" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !form.name.trim()} onClick={save}>Save rule</button>}>
      <Field label="Name"><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
      <div className="cols two">
        <Field label="Kind"><Select value={form.kind} onChange={(kind) => setForm({ ...form, kind })} options={[{ value: "row", label: "Limit rows" }, { value: "mask", label: "Hide columns" }, { value: "unmask", label: "Show hidden columns" }]} /></Field>
        <Field label="Applies to"><Select value={form.subject_type} onChange={(subject_type) => setForm({ ...form, subject_type, subject_id: "" })} options={[{ value: "everyone", label: "Everyone" }, { value: "user", label: "One person" }, { value: "group", label: "One group" }]} /></Field>
      </div>
      {form.subject_type === "user" && <Field label="Person"><Select value={form.subject_id} onChange={(subject_id) => setForm({ ...form, subject_id })} empty="Choose" options={(users.data?.items ?? []).map((u) => ({ value: u.id, label: u.display_name }))} /></Field>}
      {form.subject_type === "group" && <Field label="Group"><Select value={form.subject_id} onChange={(subject_id) => setForm({ ...form, subject_id })} empty="Choose" options={(groups.data?.items ?? []).map((g) => ({ value: g.id, label: g.name }))} /></Field>}
      {form.kind === "row" ? (
        <>
          <Field label="Datasets"><MultiPick value={form.dataset_ids} onChange={(dataset_ids) => setForm({ ...form, dataset_ids })} all="All datasets" options={(datasets.data?.items ?? []).map((d) => ({ value: d.id, label: d.label }))} /></Field>
          <div className="cols two">
            <Field label="Breakdown"><input value={form.term} onChange={(e) => setForm({ ...form, term: e.target.value })} /></Field>
            <Field label="Rule"><Select value={form.op} onChange={(op) => setForm({ ...form, op })} options={[{ value: "in", label: "Is one of" }, { value: "not_in", label: "Is not one of" }]} /></Field>
          </div>
          <Field label="Values" hint="Or leave empty and use an attribute"><input value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value, attribute: "" })} /></Field>
          <Field label="Person attribute" hint="For example plant"><input value={form.attribute} onChange={(e) => setForm({ ...form, attribute: e.target.value })} /></Field>
        </>
      ) : (
        <>
          <Field label="Dataset"><Select value="" empty="Choose a dataset to list its fields" onChange={loadFields} options={(datasets.data?.items ?? []).map((d) => ({ value: d.id, label: d.label }))} /></Field>
          <Field label="Fields"><MultiPick value={form.field_ids} onChange={(field_ids) => setForm({ ...form, field_ids })} all="None" options={fields.map((f) => ({ value: f.id, label: f.label }))} /></Field>
        </>
      )}
      <Check checked={form.enabled} onChange={(enabled) => setForm({ ...form, enabled })}>Rule is on</Check>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function Settings() {
  const settings = useLoad<Record<string, string | number | boolean | string[] | Record<string, boolean>>>(["settings"], "/settings");
  const reload = useReload();
  const toast = useToast();
  const { busy, problem, run } = useTask();
  const [draft, setDraft] = useState<Record<string, unknown> | null>(null);
  const data = draft ?? settings.data;
  const set = (name: string, value: unknown) => setDraft({ ...(data ?? {}), [name]: value });
  const save = () => run(async () => {
    if (!data) return;
    await api.patch("/settings", {
      timezone: data.timezone, fiscal_year_start_month: Number(data.fiscal_year_start_month), currency: data.currency,
      session_idle_minutes: Number(data.session_idle_minutes), logo_text: data.logo_text, local_login_enabled: data.local_login_enabled,
      audit_days: Number(data.audit_days), ai_enabled: data.ai_enabled, ai_monthly_budget_usd: Number(data.ai_monthly_budget_usd),
      ai_model: data.ai_model, export_roles: data.export_roles,
    });
    setDraft(null);
    await reload("settings");
    toast("Settings saved");
  });
  return (
    <Loaded request={settings}>
      {() => data && (
        <section className="card stack">
          <div className="cols two">
            <Field label="Time zone"><input value={String(data.timezone)} onChange={(e) => set("timezone", e.target.value)} /></Field>
            <Field label="Currency of the source data"><input value={String(data.currency)} maxLength={3} onChange={(e) => set("currency", e.target.value.toUpperCase())} /></Field>
            <Field label="First month of the fiscal year"><input type="number" min={1} max={12} value={Number(data.fiscal_year_start_month)} onChange={(e) => set("fiscal_year_start_month", Number(e.target.value))} /></Field>
            <Field label="Sign out after idle minutes"><input type="number" min={5} max={30} value={Number(data.session_idle_minutes)} onChange={(e) => set("session_idle_minutes", Number(e.target.value))} /></Field>
            <Field label="Workspace name"><input value={String(data.logo_text)} onChange={(e) => set("logo_text", e.target.value)} /></Field>
            <Field label="Keep audit logs (days)"><input type="number" min={30} value={Number(data.audit_days)} onChange={(e) => set("audit_days", Number(e.target.value))} /></Field>
            <Field label="AI model name" hint="Used only when Microsoft Foundry is configured"><input value={String(data.ai_model)} onChange={(e) => set("ai_model", e.target.value)} /></Field>
            <Field label="Monthly AI budget, US dollars"><input type="number" value={Number(data.ai_monthly_budget_usd)} onChange={(e) => set("ai_monthly_budget_usd", Number(e.target.value))} /></Field>
          </div>
          <Check checked={Boolean(data.ai_enabled)} onChange={(v) => set("ai_enabled", v)}>AI features are on</Check>
          <Check checked={Boolean(data.local_login_enabled)} onChange={(v) => set("local_login_enabled", v)}>Emergency sign-in is allowed</Check>
          <Field label="Roles that may export"><MultiPick value={(data.export_roles as string[]) ?? []} onChange={(v) => set("export_roles", v)} all="None" options={ROLES.filter((r) => r !== "Auditor").map((r) => ({ value: r, label: r }))} /></Field>
          <button type="button" className="btn main-action" disabled={busy} onClick={save} style={{ alignSelf: "flex-start" }}>Save settings</button>
          {problem && <Problem text={problem} />}
        </section>
      )}
    </Loaded>
  );
}

function AiUse() {
  const usage = useLoad<{ calls: number; cost_usd: number; budget_usd: number; engine: string; acceptance_rate: number | null; features: { feature: string; calls: number; tokens: number; cost_usd: number }[] }>(["ai-usage"], "/ai-usage");
  return (
    <Loaded request={usage}>
      {(data) => (
        <section className="card stack">
          <p>This month: {data.calls} calls, ${data.cost_usd.toFixed(2)} of ${data.budget_usd}. Engine: {data.engine}.{data.acceptance_rate !== null && ` Suggestions accepted: ${Math.round(data.acceptance_rate * 100)}%.`}</p>
          <table className="data">
            <thead><tr><th>Feature</th><th className="num">Calls</th><th className="num">Tokens</th><th className="num">Cost</th></tr></thead>
            <tbody>{data.features.map((f) => <tr key={f.feature}><th scope="row">{f.feature}</th><td className="num">{f.calls}</td><td className="num">{f.tokens}</td><td className="num">${f.cost_usd.toFixed(2)}</td></tr>)}</tbody>
          </table>
        </section>
      )}
    </Loaded>
  );
}

function Jobs() {
  const jobs = useLoad<{ items: { id: string; kind: string; status: string; attempts: number; created_at: string; error: string }[] }>(["jobs"], "/jobs", { every: 8000 });
  return (
    <Loaded request={jobs}>
      {({ items }) => (
        <div className="card scroll" style={{ padding: 0 }}>
          <table className="data">
            <thead><tr><th>Job</th><th>State</th><th>Started</th><th>Problem</th></tr></thead>
            <tbody>{items.map((j) => <tr key={j.id}><th scope="row">{j.kind}</th><td>{j.status}</td><td>{when(j.created_at)}</td><td className="small">{j.error}</td></tr>)}</tbody>
          </table>
        </div>
      )}
    </Loaded>
  );
}
