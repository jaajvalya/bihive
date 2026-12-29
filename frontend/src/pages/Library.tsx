import { useState } from "react";
import { Link } from "react-router-dom";

import { api, query } from "../lib/api";
import { when } from "../lib/format";
import { useCan, useLoad, useReload } from "../lib/hooks";
import type { BoardSummary } from "../lib/types";
import { Check, Empty, Field, Loaded, PageHead, Select } from "../ui/ui";

export function Library() {
  const can = useCan();
  const reload = useReload();
  const [q, setQ] = useState("");
  const [domain, setDomain] = useState("");
  const [favourite, setFavourite] = useState(false);
  const all = useLoad<{ items: BoardSummary[]; domains: string[] }>(["dashboards"], `/dashboards${query({ limit: 200 })}`);
  const text = q.trim().toLowerCase();
  const star = async (board: BoardSummary) => {
    await api.put(`/dashboards/${board.id}/favourite?on=${!board.favourite}`);
    await reload("dashboards", "home");
  };
  return (
    <>
      <PageHead title="Dashboards" sub="Dashboards you own and dashboards shared with you">
        {can("dashboards.create") && <Link className="btn main-action" to="/dashboards/new">New dashboard</Link>}
      </PageHead>
      <Loaded request={all} height={300}>
        {(data) => {
          const shown = data.items.filter((b) => (!domain || b.domain === domain) && (!favourite || b.favourite) && (!text || `${b.name} ${b.description} ${b.owner}`.toLowerCase().includes(text)));
          return (
            <>
              <div className="card filters" style={{ marginBottom: 16 }}>
                <Field label="Find"><input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name, text or owner" /></Field>
                <Field label="Domain"><Select value={domain} onChange={setDomain} empty="All domains" options={data.domains.filter(Boolean).map((d) => ({ value: d, label: d }))} /></Field>
                <div className="row" style={{ minHeight: 40 }}><Check checked={favourite} onChange={setFavourite}>Only favourites</Check></div>
              </div>
              {shown.length ? (
                <div className="cols three">
                  {shown.map((b) => (
                    <article key={b.id} className="card board-card">
                      <div className="row between" style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>
                        <Link className="strong title" to={`/dashboards/${b.id}${b.published_version ? "" : "?draft=1"}`}>{b.name}</Link>
                        <button type="button" className="icon" aria-pressed={b.favourite} aria-label={`Favourite ${b.name}`} onClick={() => star(b)}>{b.favourite ? "★" : "☆"}</button>
                      </div>
                      <p className="grow">{b.description || <span className="muted">No description</span>}</p>
                      <p className="muted small">{b.domain && `${b.domain}. `}{b.owner}, {when(b.updated_at)}</p>
                      {!b.published_version && <span><span className="badge plain">Draft</span></span>}
                    </article>
                  ))}
                </div>
              ) : <Empty title={data.items.length ? "No dashboard matches" : "No dashboards yet"}>{data.items.length ? "Try other words or clear the filters." : "Dashboards that are shared with you show here."}</Empty>}
            </>
          );
        }}
      </Loaded>
    </>
  );
}
