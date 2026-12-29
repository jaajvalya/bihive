import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { ExportDialog } from "../board/ExportDialog";
import { PeriodPick } from "../board/PeriodPick";
import { ShareDialog, VersionsDialog } from "../board/ShareDialog";
import { Tile, type PageState, type Shown } from "../board/Tile";
import type { Mark } from "../charts/options";
import { api, message } from "../lib/api";
import { periodText, when } from "../lib/format";
import { useCan, useCatalog, useLoad, useMe, useReload } from "../lib/hooks";
import type { Board, Summary, TileData } from "../lib/types";
import { Confirm, Dialog, Field, Loaded, MultiPick, PageHead, Popover, Problem, useTask, useToast } from "../ui/ui";

export function BoardView() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const draft = params.get("draft") === "1";
  const request = useLoad<Board>(["dashboard", id, draft], `/dashboards/${id}${draft ? "?draft=true" : ""}`);
  return <Loaded request={request} height={500}>{(board) => <View key={`${board.id}-${draft}`} board={board} />}</Loaded>;
}

function readState(text: string | null, board: Board): PageState {
  const base = { period: board.filters.period ?? null, terms: board.filters.defaults ?? {} };
  try {
    return text ? { ...base, ...(JSON.parse(text) as PageState) } : base;
  } catch {
    return base;
  }
}

function View({ board }: { board: Board }) {
  const me = useMe();
  const can = useCan();
  const go = useNavigate();
  const client = useQueryClient();
  const reload = useReload();
  const toast = useToast();
  const catalog = useCatalog();
  const [params, setParams] = useSearchParams();
  const encoded = params.get("f");
  // Filters live in the address, so a link opens the same view.
  const page = useMemo(() => readState(encoded, board), [encoded, board]);
  const [refreshedAt, setRefreshedAt] = useState(0);
  const [dialog, setDialog] = useState("");
  const [single, setSingle] = useState<Shown | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const shown = useRef(new Map<string, Shown>());
  const { run, busy } = useTask();

  const setPage = useCallback((next: PageState | null) => {
    setParams((old) => {
      const changed = new URLSearchParams(old);
      if (next) changed.set("f", JSON.stringify(next));
      else changed.delete("f");
      return changed;
    }, { replace: true });
  }, [setParams]);

  const onPick = useCallback((mark: Mark) => {
    const now = page.terms[mark.term] ?? [];
    const next = now.length === 1 && now[0] === mark.value ? [] : [mark.value];
    setPage({ ...page, terms: { ...page.terms, [mark.term]: next } });
  }, [page, setPage]);

  const name = (slug: string) => catalog.data?.dimensions.find((d) => d.slug === slug)?.name ?? slug.replaceAll("_", " ");
  // A clicked mark can filter by a breakdown that has no control of its own, so it gets one here.
  const terms = [...new Set([...board.filters.terms, ...Object.keys(page.terms).filter((t) => page.terms[t].length)])];
  const active = Object.entries(page.terms).filter(([, v]) => v.length);
  const labels = [`Period: ${periodText(page.period)}`, ...active.map(([t, v]) => `${name(t)}: ${v.join(", ")}`)];
  const favourite = () => run(async () => {
    await api.put(`/dashboards/${board.id}/favourite?on=${!board.favourite}`);
    await reload("dashboard", "dashboards", "home");
  });
  const publish = () => run(async () => {
    const { version } = await api.post<{ version: number }>(`/dashboards/${board.id}/publish`);
    await reload("dashboard", "dashboards");
    go(`/dashboards/${board.id}`);
    toast(`Version ${version} is published`);
  }).then((ok) => !ok && toast("The dashboard could not be published", { bad: true }));

  return (
    <>
      <PageHead
        title={board.name}
        sub={<>
          Data as of {when(board.last_refresh_at ?? board.updated_at)}. {board.is_draft ? "Draft, only you can see it" : `Version ${board.published_version}, by ${board.owner}`}
          {board.unpublished_changes && !board.is_draft && <>. <Link to="?draft=1">You have changes that are not published</Link></>}
        </>}
      >
        <button type="button" className="btn" aria-pressed={board.favourite} onClick={favourite} disabled={busy} title={board.favourite ? "Remove from favourites" : "Add to favourites"}>{board.favourite ? "★" : "☆"} Favourite</button>
        {board.can_edit && !board.is_draft && <button type="button" className="btn" onClick={() => setDialog("share")}>Share</button>}
        {board.can_edit && <Link className="btn" to={`/dashboards/${board.id}/edit`}>Edit</Link>}
        <button type="button" className="btn" onClick={() => { setRefreshedAt(Date.now()); toast("Reading the newest data"); }}>Refresh</button>
        {board.can_edit && (
          <Popover label="⋯" name="More actions" right>
            {(close) => <>
              {board.published_version && <button type="button" className="item" onClick={() => { setDialog("versions"); close(); }}>Version history</button>}
              {can("schedules.create") && board.published_version && <Link className="item" to={`/reports?tab=schedules&dashboard=${board.id}`}>Schedule delivery</Link>}
              <button type="button" className="item" onClick={() => { setDialog("delete"); close(); }}>Delete</button>
            </>}
          </Popover>
        )}
        {board.is_draft && board.can_edit ? <button type="button" className="btn main-action" onClick={publish} disabled={busy}>Publish</button>
          : me.can_export && <button type="button" className="btn main-action" onClick={() => setDialog("export")}>Export</button>}
      </PageHead>

      <div className="card filters" role="group" aria-label="Filters">
        <div className="field"><span>Period</span><PeriodPick value={page.period} onChange={(period) => setPage({ ...page, period })} /></div>
        {terms.map((term) => (
          <div className="field" key={term}>
            <span>{name(term)}</span>
            <MultiPick
              value={page.terms[term] ?? []} all={`All ${name(term).toLowerCase()}s`}
              load={async () => (await api.get<{ items: unknown[] }>(`/filter-values?term=${term}`)).items.map((v) => ({ value: String(v), label: String(v) }))}
              onChange={(value) => setPage({ ...page, terms: { ...page.terms, [term]: value } })}
            />
          </div>
        ))}
        <div className="row push" style={{ minHeight: 40 }}>
          {encoded && <button type="button" className="link" onClick={() => setPage(null)}>Clear filters</button>}
          {!board.is_draft && <button type="button" className="link" onClick={() => setDialog("view")}>Save my view</button>}
          {board.views.length > 0 && (
            <Popover label="My views" className="link" right>
              {(close) => board.views.map((v) => (
                <div key={v.id} className="row" style={{ flexWrap: "nowrap" }}>
                  <button type="button" className="item" onClick={() => { setPage({ period: v.state.period ?? null, terms: v.state.terms ?? {} }); close(); }}>{v.name}</button>
                  <button type="button" className="icon" aria-label={`Delete view ${v.name}`} onClick={async () => { await api.remove(`/views/${v.id}`); await reload("dashboard"); }}>✕</button>
                </div>
              ))}
            </Popover>
          )}
        </div>
      </div>

      <div className="board">
        {[...board.tiles].sort((a, b) => a.y - b.y || a.x - b.x).map((tile) => (
          <div key={tile.id} style={{ gridColumn: `${tile.x + 1} / span ${tile.w}`, gridRow: `${tile.y + 1} / span ${tile.h}`, display: "grid", minWidth: 0 }}>
            <Placed tile={tile} page={page} refreshedAt={refreshedAt} catalog={catalog.data} currency={me.rules.currency} onPick={onPick} shown={shown.current} onExport={me.can_export ? setSingle : undefined} />
          </div>
        ))}
      </div>
      {me.settings.ai_enabled && <Insights board={board} page={page} onReady={setSummary} />}

      {dialog === "export" && <ExportDialog title={board.name} filters={labels} summary={summary} onClose={() => setDialog("")} tiles={[...board.tiles].sort((a, b) => a.y - b.y || a.x - b.x).map((t) => shown.current.get(t.id!) ?? { title: t.title, chart: t.chart, plan: t.plan, options: t.options })} />}
      {single && <ExportDialog title={single.title} filters={labels} tiles={[single]} onClose={() => setSingle(null)} />}
      {dialog === "share" && <ShareDialog board={board} onClose={() => setDialog("")} />}
      {dialog === "versions" && <VersionsDialog board={board} onClose={() => setDialog("")} />}
      {dialog === "view" && <SaveView board={board} page={page} onClose={() => setDialog("")} />}
      {dialog === "delete" && (
        <Confirm title={`Delete ${board.name}?`} text="The dashboard, its versions and everyone's saved views are removed. This cannot be undone." action="Delete dashboard" danger onClose={() => setDialog("")}
          onConfirm={async () => { await api.remove(`/dashboards/${board.id}`); client.removeQueries({ queryKey: ["dashboard", board.id] }); await reload("dashboards", "home"); go("/dashboards"); }} />
      )}
    </>
  );
}

/** Keeps a stable callback for each tile, so tiles do not report themselves again on every render. */
function Placed({ shown, tile, ...rest }: Omit<React.ComponentProps<typeof Tile>, "onShow"> & { shown: Map<string, Shown> }) {
  const onShow = useCallback((s: Shown) => void shown.set(tile.id!, s), [shown, tile.id]);
  return <Tile tile={tile} {...rest} onShow={onShow} />;
}

function SaveView({ board, page, onClose }: { board: Board; page: PageState; onClose: () => void }) {
  const [name, setName] = useState("");
  const { busy, problem, run } = useTask();
  const reload = useReload();
  const toast = useToast();
  const save = () => run(async () => {
    await api.post(`/dashboards/${board.id}/views`, { name, state: page });
    await reload("dashboard");
    toast(`Saved as “${name}”. Only you can see it.`);
    onClose();
  });
  return (
    <Dialog title="Save my view" onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !name.trim()} onClick={save}>Save view</button>}>
      <p>Keeps the period and filters on screen under a name of your choice.</p>
      <Field label="Name"><input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoFocus /></Field>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

function Insights({ board, page, onReady }: { board: Board; page: PageState; onReady: (summary: Summary | null) => void }) {
  const [open, setOpen] = useState(false);
  const [rated, setRated] = useState(false);
  const tiles = useMemo(() => board.tiles.filter((t): t is TileData & { plan: NonNullable<TileData["plan"]> } => t.plan !== null).slice(0, 20).map((t) => {
    const filters = Object.entries(page.terms).filter(([, v]) => v.length).map(([term, value]) => ({ term, op: "in", value, optional: true }));
    return { chart: t.chart, plan: { ...t.plan, filters: [...(t.plan.filters ?? []), ...filters], period: t.plan.period && page.period ? page.period : t.plan.period } };
  }), [board.tiles, page]);
  const request = useQuery<Summary>({
    queryKey: ["insights", tiles], staleTime: 900_000, retry: false,
    queryFn: async ({ signal }) => {
      // Waits a moment, so choosing several filters asks only once.
      await new Promise((resolve) => setTimeout(resolve, 900));
      signal.throwIfAborted();
      const found = await api.post<Summary>("/insights", { tiles }, { signal });
      onReady(found);
      return found;
    },
  });
  const rate = async (useful: boolean) => {
    setRated(true);
    await api.post("/insights/feedback", { useful, text: request.data?.sentences.join(" ") ?? "" }).catch(() => {});
  };
  const data = request.data;
  return (
    <section className="card insights" style={{ marginTop: 16 }} aria-label="Insights">
      <h2>Insights</h2>
      <p className="muted small">{data && data.engine !== "built-in rules" ? "Written by AI from the numbers on this page" : "Written automatically, by built-in rules, from the numbers on this page"}</p>
      <div style={{ marginTop: 12 }}>
        {request.error ? <p className="muted">{message(request.error)}</p> : !data ? <div className="bones" style={{ height: 60 }} /> : data.sentences.map((s) => <p key={s}>{s}</p>)}
      </div>
      {open && data && <div className="note" style={{ marginBottom: 10 }}><ul style={{ margin: 0, paddingLeft: 18 }}>{data.facts.map((f) => <li key={f}>{f}</li>)}</ul></div>}
      {data && data.facts.length > 0 && (
        <div className="row between">
          <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Hide the numbers used" : "Show the numbers used"}</button>
          <span className="muted">{rated ? "Thank you" : <>Useful? <button type="button" className="link" onClick={() => rate(true)}>Yes</button> <button type="button" className="link" onClick={() => rate(false)}>No</button></>}</span>
        </div>
      )}
    </section>
  );
}
