// Dashboard editor. Tiles move and resize with the mouse or the arrow keys, and stay a draft until published.
import { useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { PeriodPick } from "../board/PeriodPick";
import { GRAINS, Tile, type PageState } from "../board/Tile";
import { api } from "../lib/api";
import { useCatalog, useLoad, useMe, useReload } from "../lib/hooks";
import { useLeaveGuard } from "../lib/leave";
import { bottom, change, settle } from "../lib/layout";
import type { Board, BoardFilters, Catalog, Plan, TileData } from "../lib/types";
import { Check, Field, Loaded, MultiPick, PageHead, Problem, Select, useTask, useToast } from "../ui/ui";

const CHARTS: [string, string][] = [
  ["card", "KPI card"], ["line", "Line"], ["bar", "Bar"], ["stacked_bar", "Stacked bar"], ["area", "Area"],
  ["scatter", "Scatter"], ["heatmap", "Heatmap"], ["table", "Table"], ["pivot", "Pivot"], ["text", "Text"],
];
const ROW = 78;

interface Draft {
  name: string;
  description: string;
  domain: string;
  filters: BoardFilters;
  refresh_every_hours: number | null;
  tiles: TileData[];
}

export function Editor() {
  const { id } = useParams();
  const request = useLoad<Board>(["dashboard", id, true], `/dashboards/${id}?draft=true`, { enabled: id !== undefined, stale: 0 });
  const catalog = useCatalog();
  if (id === undefined) {
    const blank: Draft = { name: "", description: "", domain: "", filters: { terms: [], defaults: {}, period: { last: 12, unit: "month" } }, refresh_every_hours: null, tiles: [] };
    return <Loaded request={catalog}>{(found) => <Canvas start={blank} catalog={found} />}</Loaded>;
  }
  return <Loaded request={request} height={500}>{(board) => <Loaded request={catalog}>{(found) => <Canvas key={board.id} start={board} board={board} catalog={found} />}</Loaded>}</Loaded>;
}

function Canvas({ start, board, catalog }: { start: Draft; board?: Board; catalog: Catalog }) {
  const me = useMe();
  const go = useNavigate();
  const reload = useReload();
  const toast = useToast();
  const [draft, setDraft] = useState<Draft>(() => ({ ...start, tiles: start.tiles.map((t) => ({ ...t, id: t.id ?? crypto.randomUUID() })) }));
  const [version, setVersion] = useState(board?.row_version);
  const [chosen, setChosen] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const { busy, problem, run, setProblem } = useTask();
  const grid = useRef<HTMLDivElement>(null);
  const page = useMemo<PageState>(() => ({ period: draft.filters.period, terms: draft.filters.defaults }), [draft.filters]);
  const tile = draft.tiles.find((t) => t.id === chosen);
  const guard = useLeaveGuard(dirty);

  const edit = (patch: Partial<Draft>) => {
    setDraft((old) => ({ ...old, ...patch }));
    setDirty(true);
  };
  const editTile = (id: string, patch: Partial<TileData>) => edit({ tiles: draft.tiles.map((t) => (t.id === id ? { ...t, ...patch } : t)) });
  const add = (chart: string) => {
    const first = catalog.indicators[0];
    const id = crypto.randomUUID();
    const size = chart === "card" ? { w: 3, h: 2 } : { w: 6, h: 4 };
    const plan: Plan | null = chart === "text" || !first ? null : defaultPlan(chart, first.slug, catalog);
    const title = chart === "text" ? "Note" : first?.name ?? "Tile";
    edit({ tiles: settle([...draft.tiles, { id, title, chart, plan, options: chart === "text" ? { text: "" } : {}, x: 0, y: bottom(draft.tiles), ...size }]) });
    setChosen(id);
  };
  const remove = (id: string) => {
    edit({ tiles: settle(draft.tiles.filter((t) => t.id !== id)) });
    setChosen(null);
  };

  const save = async () => {
    if (!draft.name.trim()) throw new Error("Give the dashboard a name");
    // New tiles have an ID made in the browser. The server replaces it with its own.
    const known = new Set(board?.tiles.map((t) => t.id));
    const body = { ...draft, tiles: draft.tiles.map((t) => ({ ...t, id: known.has(t.id) ? t.id : null })) };
    if (board) {
      const saved = await api.put<{ row_version: number }>(`/dashboards/${board.id}`, body, version);
      setVersion(saved.row_version);
      return board.id;
    }
    return (await api.post<{ id: string }>("/dashboards", body)).id;
  };
  const finish = (publish: boolean) => run(async () => {
    const id = await save();
    if (publish) await api.post(`/dashboards/${id}/publish`);
    guard.release();
    await reload("dashboards", "home");
    toast(publish ? "The dashboard is published" : "Draft saved");
    go(`/dashboards/${id}${publish ? "" : "?draft=1"}`, { replace: true });
    await reload("dashboard");
  });

  const drag = (event: React.PointerEvent, item: TileData, mode: "move" | "size") => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.stopPropagation();
    setChosen(item.id!);
    const [x, y] = [event.clientX, event.clientY];
    const column = (grid.current!.clientWidth + 16) / 12;
    const before = draft.tiles;
    const move = (e: PointerEvent) => {
      const [dx, dy] = [Math.round((e.clientX - x) / column), Math.round((e.clientY - y) / ROW)];
      setDraft((old) => ({ ...old, tiles: change(before, item.id!, mode === "move" ? { x: item.x + dx, y: item.y + dy } : { w: item.w + dx, h: item.h + dy }) }));
      if (dx || dy) setDirty(true);
    };
    const stop = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", stop);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", stop);
  };
  const keys = (event: React.KeyboardEvent, item: TileData) => {
    if (event.target !== event.currentTarget) return;
    const steps: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const step = steps[event.key];
    if (step) {
      event.preventDefault();
      edit({ tiles: change(draft.tiles, item.id!, event.shiftKey ? { w: item.w + step[0], h: item.h + step[1] } : { x: item.x + step[0], y: item.y + step[1] }) });
    } else if (event.key === "Delete" || event.key === "Backspace") remove(item.id!);
    else if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setChosen(item.id!); }
  };

  return (
    <>
      <PageHead title={board ? `Edit ${board.name}` : "New dashboard"} sub="Changes stay in your draft until you publish">
        <button type="button" className="btn" onClick={() => go(board ? `/dashboards/${board.id}` : "/dashboards")}>Cancel</button>
        <button type="button" className="btn outline" disabled={busy} onClick={() => finish(false)}>Save draft</button>
        <button type="button" className="btn main-action" disabled={busy || !draft.tiles.length} onClick={() => finish(true)}>Publish</button>
      </PageHead>
      {guard.dialog}
      {problem && <div style={{ marginBottom: 12 }}><Problem text={problem} retry={() => setProblem("")} /></div>}
      <div className="editor">
        <div>
          <div className="card row" role="group" aria-label="Add a tile">
            <span className="muted">Add</span>
            {CHARTS.map(([id, name]) => <button key={id} type="button" className="btn small" onClick={() => add(id)}>{name}</button>)}
          </div>
          {draft.tiles.length === 0 && <div className="card empty" style={{ marginTop: 16 }}><h3>This dashboard is empty</h3>Choose a tile type above to start.</div>}
          <div className="board" ref={grid}>
            {draft.tiles.map((t) => (
              <div
                key={t.id} tabIndex={0} role="button" aria-pressed={t.id === chosen}
                aria-label={`${t.title}. Column ${t.x + 1}, row ${t.y + 1}. Arrow keys move, Shift and arrow keys resize, Delete removes.`}
                className={t.id === chosen ? "tile selected" : "tile"} style={{ gridColumn: `${t.x + 1} / span ${t.w}`, gridRow: `${t.y + 1} / span ${t.h}`, border: 0, display: "grid" }}
                onPointerDown={(e) => drag(e, t, "move")} onKeyDown={(e) => keys(e, t)}
              >
                <Tile tile={t} page={page} currency={me.rules.currency} plain />
                <span className="resize" aria-hidden="true" onPointerDown={(e) => drag(e, t, "size")} />
              </div>
            ))}
          </div>
        </div>
        <aside className="card editor-side stack" aria-label="Settings">
          {tile ? <TileSettings key={tile.id} tile={tile} catalog={catalog} onChange={(patch) => editTile(tile.id!, patch)} onRemove={() => remove(tile.id!)} onDone={() => setChosen(null)} />
            : <BoardSettings draft={draft} catalog={catalog} onChange={edit} />}
        </aside>
      </div>
    </>
  );
}

function defaultPlan(chart: string, slug: string, catalog: Catalog): Plan {
  const item = catalog.indicators.find((i) => i.slug === slug);
  const by = item?.breakdowns.find((b) => catalog.dimensions.some((d) => d.slug === b)) ?? catalog.dimensions[0]?.slug;
  const grain = item?.grain ?? "month";
  const dimensions = { card: [], line: [grain], area: [grain], bar: [by], stacked_bar: [grain, by], heatmap: [by, grain], pivot: [by, "quarter"], table: [by], scatter: [by] }[chart] ?? [];
  return { measures: [item ? { indicator: slug } : { term: slug }], dimensions, period: { last: 12, unit: "month" } };
}

function BoardSettings({ draft, catalog, onChange }: { draft: Draft; catalog: Catalog; onChange: (patch: Partial<Draft>) => void }) {
  const filters = (patch: Partial<BoardFilters>) => onChange({ filters: { ...draft.filters, ...patch } });
  return (
    <>
      <h2>Dashboard</h2>
      <Field label="Name"><input value={draft.name} maxLength={200} onChange={(e) => onChange({ name: e.target.value })} /></Field>
      <Field label="Description"><textarea value={draft.description} onChange={(e) => onChange({ description: e.target.value })} /></Field>
      <Field label="Domain"><input value={draft.domain} maxLength={100} onChange={(e) => onChange({ domain: e.target.value })} placeholder="For example Production" /></Field>
      <Field label="Period when it opens"><PeriodPick value={draft.filters.period} onChange={(period) => filters({ period })} /></Field>
      <Field label="Filters readers can use" hint="A tile that cannot use a filter says so">
        <MultiPick value={draft.filters.terms} onChange={(terms) => filters({ terms: terms.slice(0, 10), defaults: Object.fromEntries(Object.entries(draft.filters.defaults).filter(([t]) => terms.includes(t))) })} all="None" options={catalog.dimensions.map((d) => ({ value: d.slug, label: d.name }))} />
      </Field>
      <Field label="Refresh on a schedule">
        <Select value={String(draft.refresh_every_hours ?? "")} empty="Only when someone asks" onChange={(v) => onChange({ refresh_every_hours: v ? Number(v) : null })} options={[1, 4, 12, 24, 168].map((h) => ({ value: String(h), label: h === 168 ? "Every week" : h === 24 ? "Every day" : h === 1 ? "Every hour" : `Every ${h} hours` }))} />
      </Field>
      <p className="muted small">Select a tile to change it. With the keyboard, use the arrow keys to move it and Shift with the arrow keys to resize it.</p>
    </>
  );
}

function TileSettings({ tile, catalog, onChange, onRemove, onDone }: { tile: TileData; catalog: Catalog; onChange: (patch: Partial<TileData>) => void; onRemove: () => void; onDone: () => void }) {
  const [auto, setAuto] = useState(true);
  const plan = tile.plan;
  const all = useMemo(() => [
    ...catalog.indicators.map((i) => ({ value: i.slug, label: i.name, datasets: i.datasets, kind: i.kind })),
    ...catalog.measures.map((m) => ({ value: m.slug, label: m.name, datasets: m.datasets, kind: "Term" })),
  ], [catalog]);
  const isIndicator = (slug: string) => catalog.indicators.some((i) => i.slug === slug);
  const used = plan?.measures.map((m) => m.indicator ?? m.term ?? "") ?? [];
  // Only measures and breakdowns that live in the same dataset can share a tile.
  const datasets = used.length ? all.filter((o) => used.includes(o.value)).map((o) => o.datasets).reduce((a, b) => a.filter((d) => b.includes(d)), all.find((o) => o.value === used[0])?.datasets ?? []) : [];
  const fits = (list: string[]) => !datasets.length || list.some((d) => datasets.includes(d));
  const timed = catalog.datasets.some((d) => datasets.includes(d.id) && d.has_time);
  const dimensions = [
    ...(timed || !datasets.length ? GRAINS.map((g) => ({ value: g, label: g[0].toUpperCase() + g.slice(1) })) : []),
    ...catalog.dimensions.filter((d) => fits(d.datasets)).map((d) => ({ value: d.slug, label: d.name })),
  ];
  const several = ["table", "scatter", "line", "bar", "pivot"].includes(tile.chart);
  const slots = { card: 0, line: 2, area: 2, bar: 1, stacked_bar: 2, scatter: 1, heatmap: 2, pivot: 2, table: 4 }[tile.chart] ?? 0;
  const label = (slug: string) => all.find((o) => o.value === slug)?.label ?? slug;

  const setPlan = (patch: Partial<Plan>) => {
    const next = { ...plan!, ...patch };
    const names = next.dimensions.map((d) => dimensions.find((o) => o.value === d)?.label.toLowerCase() ?? d);
    const title = next.measures.map((m) => label(m.indicator ?? m.term!)).join(" and ") + (names.length ? ` by ${names.join(" and ")}` : "");
    onChange({ plan: next, ...(auto && next.measures.length ? { title } : {}) });
  };
  const setMeasures = (slugs: string[]) => {
    const kept = plan!.dimensions.filter((d) => GRAINS.includes(d) || catalog.dimensions.find((x) => x.slug === d)?.datasets.some((s) => all.find((o) => o.value === slugs[0])?.datasets.includes(s)));
    setPlan({ measures: slugs.map((s) => (isIndicator(s) ? { indicator: s } : { term: s })), dimensions: kept, sort: [] });
  };
  const setChart = (chart: string) => {
    if (chart === "text") return onChange({ chart, plan: null, options: { text: "" } });
    const base = plan ?? defaultPlan(chart, used[0] ?? catalog.indicators[0]?.slug, catalog);
    const wanted = defaultPlan(chart, base.measures[0]?.indicator ?? base.measures[0]?.term ?? "", catalog).dimensions;
    const measures = ["table", "scatter", "line", "bar", "pivot"].includes(chart) ? base.measures : base.measures.slice(0, 1);
    onChange({ chart, plan: { ...base, measures, dimensions: wanted, sort: [] } });
  };
  const setDimension = (index: number, value: string) => {
    const next = [...plan!.dimensions];
    if (value) next[index] = value;
    else next.splice(index, 1);
    setPlan({ dimensions: [...new Set(next)], sort: [] });
  };

  return (
    <>
      <div className="row between"><h2>Tile</h2><button type="button" className="link" onClick={onDone}>Done</button></div>
      <Field label="Title"><input value={tile.title} maxLength={300} onChange={(e) => { setAuto(false); onChange({ title: e.target.value }); }} /></Field>
      <Field label="Type"><Select value={tile.chart} onChange={setChart} options={CHARTS.map(([value, name]) => ({ value, label: name }))} /></Field>
      {tile.chart === "text" && <Field label="Text"><textarea rows={6} value={String(tile.options.text ?? "")} onChange={(e) => onChange({ options: { text: e.target.value } })} /></Field>}
      {plan && <>
        {several ? (
          <Field label="Measures" hint={tile.chart === "scatter" ? "Choose two: across and up" : "Measures from one dataset can share a tile"}>
            <MultiPick value={used} onChange={(v) => v.length && setMeasures(v.slice(0, 12))} all="Choose a measure" options={all.filter((o) => fits(o.datasets) || used.includes(o.value)).map((o) => ({ value: o.value, label: `${o.label} (${o.kind})` }))} />
          </Field>
        ) : (
          <Field label="Measure"><Select value={used[0] ?? ""} onChange={(v) => setMeasures([v])} options={all.map((o) => ({ value: o.value, label: `${o.label} (${o.kind})` }))} /></Field>
        )}
        {Array.from({ length: slots }, (_, i) => i).filter((i) => i <= plan.dimensions.length).map((i) => (
          <Field key={i} label={i === 0 ? "Break down by" : "Then by"}>
            <Select value={plan.dimensions[i] ?? ""} empty="Nothing" onChange={(v) => setDimension(i, v)} options={dimensions.filter((d) => d.value === plan.dimensions[i] || !plan.dimensions.includes(d.value))} />
          </Field>
        ))}
        {tile.chart !== "card" && plan.dimensions.length > 0 && (
          <Field label="Order">
            <Select value={plan.sort?.[0] ? `${plan.sort[0].by}:${plan.sort[0].dir}` : ""} empty="Automatic" onChange={(v) => setPlan({ sort: v ? [{ by: v.split(":")[0], dir: v.split(":")[1] as "asc" }] : [] })}
              options={[...used.flatMap((s) => [{ value: `${s}:desc`, label: `${label(s)}, highest first` }, { value: `${s}:asc`, label: `${label(s)}, lowest first` }]), { value: `${plan.dimensions[0]}:asc`, label: "Name or date, first to last" }]} />
          </Field>
        )}
        {["bar", "table"].includes(tile.chart) && <Field label="Show"><Select value={String(plan.limit ?? 1000)} onChange={(v) => setPlan({ limit: Number(v) })} options={[5, 10, 15, 25, 1000].map((n) => ({ value: String(n), label: n === 1000 ? "All rows" : `First ${n}` }))} /></Field>}
        <Check checked={plan.period !== null && plan.period !== undefined} onChange={(on) => setPlan({ period: on ? { last: 12, unit: "month" } : null })}>Follows the period of the page</Check>
      </>}
      <button type="button" className="btn danger" onClick={onRemove}>Remove tile</button>
    </>
  );
}
