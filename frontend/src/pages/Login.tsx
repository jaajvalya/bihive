import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../lib/api";
import { initials } from "../lib/format";
import { Field, Loaded, Problem, useTask } from "../ui/ui";

interface Options {
  entra: boolean;
  local: boolean;
  demo: { id: string; name: string; job_title: string; roles: string[] }[];
}

const PROBLEMS: Record<string, string> = {
  failed: "Sign-in did not work. Try again. If it keeps failing, contact support.",
  "not-assigned": "Your account has no access to BIHive yet. Ask your administrator for a role.",
  expired: "You were signed out because your session ended. Sign in again to continue.",
};

export function Login() {
  const [params] = useSearchParams();
  const client = useQueryClient();
  const options = useQuery<Options>({ queryKey: ["auth-options"], queryFn: () => api.get("/auth/options") });
  const { busy, problem, run } = useTask();
  const [form, setForm] = useState({ email: "", password: "", code: "" });
  const reason = PROBLEMS[params.get("problem") ?? ""];
  const enter = (path: string, body: unknown) => run(async () => {
    await api.post(path, body);
    client.clear();
    // A full load starts the session cleanly, with the right screens for this person.
    location.assign("/");
  });
  return (
    <main className="login">
      <div className="card stack">
        <div className="brand" style={{ padding: 0 }}>
          <svg viewBox="0 0 32 32" aria-hidden="true"><path d="M9 3.5h14L31 16l-8 12.5H9L1 16z" fill="#1462D9" /></svg>
          BIHive
        </div>
        <h1 style={{ fontSize: 20 }}>Sign in</h1>
        {reason && <div className="note" role="status">{reason}</div>}
        {problem && <Problem text={problem} />}
        <Loaded request={options}>
          {(data) => (
            <>
              {data.entra && <a className="btn main-action block" href="/api/v1/auth/login">Sign in with your company account</a>}
              {data.demo.length > 0 && (
                <section className="stack tight" aria-label="Sample people">
                  <p className="muted">This copy runs on sample data. Choose who you want to be. Each person sees different screens and data.</p>
                  {data.demo.map((p) => (
                    <button key={p.id} type="button" className="person" disabled={busy} onClick={() => enter("/auth/demo", { user_id: p.id })}>
                      <span className="avatar" aria-hidden="true">{initials(p.name)}</span>
                      <span><span className="strong">{p.name}</span><br /><span className="muted small">{p.job_title}, {p.roles.join(", ")}</span></span>
                    </button>
                  ))}
                </section>
              )}
              {data.local && (
                <form className="stack tight" onSubmit={(e) => { e.preventDefault(); void enter("/auth/local", form); }}>
                  <h2>Emergency account</h2>
                  <Field label="Email"><input type="email" autoComplete="username" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></Field>
                  <Field label="Password"><input type="password" autoComplete="current-password" required value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></Field>
                  <Field label="Code from your authenticator app"><input inputMode="numeric" autoComplete="one-time-code" required value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} /></Field>
                  <button type="submit" className="btn outline" disabled={busy}>Sign in</button>
                </form>
              )}
              {!data.entra && !data.local && !data.demo.length && <p>No sign-in method is set up. Ask your administrator.</p>}
            </>
          )}
        </Loaded>
      </div>
    </main>
  );
}
