// One tile: runs its plan with the page filters, and offers table view, drill, breakdown and definition.
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import { Chart } from "../charts/Chart";
import { openPeriod, subtitle, type Mark } from "../charts/options";
import { CardBody, PivotTable, ResultTable } from "../charts/Tables";
import { api, message } from "../lib/api";
import { when } from "../lib/format";
import type { Catalog, Filter, Period, Plan, Result, TileData } from "../lib/types";
import { Bones, Popover, Select } from "../ui/ui";
import { Details } from "./Details";

export const GRAINS = ["day", "week", "month", "quarter", "year"];
const GRAIN_NAMES: Record<string, string> = { day: "Day", week: "Week", month: "Month", quarter: "Quarter", year: "Year" };

export interface PageState {
  period: Period | null;
  terms: Record<string, string[]>;
}

export interface Shown {
  title: string;
  chart: string;
  plan: Plan | null;
  options: Record<string, unknown>;
}

interface Props {
  tile: TileData;
  page: PageState;
  catalog?: Catalog;
  currency: string;
  refreshedAt?: number;
  onPick?: (mark: Mark) => void;
  /** Tells the page what is on screen, so exports use the same plan. */
  onShow?: (shown: Shown) => void;
  onExport?: (shown: Shown) => void;
  plain?: boolean;
}

export function applyPage(plan: Plan, page: PageState, extra: Filter[] = []): Plan {
  const filters: Filter[] = [...(plan.filters ?? [])];
  for (const [term, value] of Object.entries(page.terms)) if (value.length) filters.push({ term, op: "in", value, optional: true });
  return { ...plan, filters: [...filters, ...extra], period: plan.period && page.period ? page.period : plan.period };
}

export function Tile({ tile, page, catalog, currency, refreshedAt = 0, onPick, onShow, onExport, plain }: Props) {
  const [asTable, setAsTable] = useState(false);
  const [drilling, setDrilling] = useState(false);
  const [path, setPath] = useState<Mark[]>([]);
  const [breakdown, setBreakdown] = useState<string | null>(null);
  const [swap, setSwap] = useState(false);
  const [details, setDetails] = useState(false);

  const original = tile.plan?.dimensions ?? [];
  const position = Math.max(0, original.findIndex((d) => !GRAINS.includes(d)));
  const plan = useMemo(() => {
    if (!tile.plan) return null;
    const dimensions = [...tile.plan.dimensions];
    if (breakdown && dimensions.length) dimensions[position] = breakdown;
    const steps = path.map((m) => ({ term: m.term, op: "in", value: [m.value] }));
    const sort = tile.plan.sort?.filter((s) => dimensions.includes(s.by) || tile.plan!.measures.some((m) => (m.indicator ?? m.term) === s.by));
    return applyPage({ ...tile.plan, dimensions, sort }, page, steps);
  }, [tile.plan, breakdown, path, page, position]);

  const card = tile.chart === "card";
  const request = useQuery<Result>({
    queryKey: ["tile", plan, card, refreshedAt],
    queryFn: ({ signal }) => api.post<Result>("/queries", { plan, chart: card ? "card" : tile.chart, refresh: Date.now() - refreshedAt < 5000 }, { signal }),
    enabled: plan !== null, placeholderData: keepPreviousData, staleTime: 300_000,
  });
  const shown = useMemo<Shown>(() => ({ title: tile.title, chart: tile.chart, plan, options: { ...tile.options, ...(tile.chart === "pivot" && swap ? { swap: true } : {}) } }), [tile, plan, swap]);
  useEffect(() => onShow?.(shown), [shown, onShow]);

  if (!plan) {
    return (
      <section className="tile" aria-label={tile.title}>
        <div className="tile-head"><div className="titles"><h2>{tile.title}</h2></div></div>
        <div className="tile-body scroll text-tile">{String(tile.options.text ?? "")}</div>
      </section>
    );
  }

  const result = request.data;
  const current = plan.dimensions[position];
  const child = catalog?.dimensions.find((d) => d.parent === current && result && d.datasets.includes(result.meta.dataset_id));
  const choices = catalog && result ? catalog.dimensions.filter((d) => d.datasets.includes(result.meta.dataset_id) && !plan.dimensions.includes(d.slug)) : [];
  const drill = (mark: Mark) => {
    if (!child || mark.term !== current) return;
    setPath([...path, mark]);
    setBreakdown(child.slug);
  };
  const backTo = (level: number) => {
    setBreakdown(level === 0 ? null : path[level].term);
    setPath(path.slice(0, level));
  };
  const pick = drilling && child ? drill : onPick;
  const selected = current ? page.terms[current] : undefined;
  const table = asTable || tile.chart === "table" || tile.chart === "pivot";
  const empty = result && !result.rows.length && !(card && result.card?.value !== null);
  const dimensionName = (slug: string) => GRAIN_NAMES[slug] ?? catalog?.dimensions.find((d) => d.slug === slug)?.name ?? slug;

  const notes = result ? [
    result.meta.stale && `This source is not responding. Showing data from the last refresh, ${when(result.meta.as_of)}.`,
    result.meta.late && !result.meta.stale && `The data is late. Last refresh ${when(result.meta.as_of)}.`,
    result.meta.excluded_filters.length > 0 && `Not filtered by ${result.meta.excluded_filters.map((f) => f.label.toLowerCase()).join(", ")}`,
    result.meta.truncated && `Only the first ${result.meta.row_limit.toLocaleString("en-US")} rows are shown`,
    !card && !table && openPeriod(result),
  ].filter(Boolean) : [];

  return (
    <section className={card ? "tile metric" : "tile"} aria-label={tile.title} aria-busy={request.isFetching}>
      <div className="tile-head">
        <div className="titles">
          <h2 title={tile.title}>{tile.title}</h2>
          {!card && path.length === 0 && result && <div className="muted">{subtitle(result, plan)}{drilling && child ? `. Click to open ${child.name.toLowerCase()}` : ""}</div>}
          {path.length > 0 && (
            <nav className="crumbs" aria-label={`Level of ${tile.title}`}>
              {path.map((step, i) => <span key={i}><button type="button" onClick={() => backTo(i)}>{i === 0 ? `All ${step.label.toLowerCase()}s` : path[i - 1].value}</button> /</span>)}
              <span>{path.at(-1)!.value}, by {dimensionName(current).toLowerCase()}</span>
            </nav>
          )}
        </div>
        {!plain && (
          <div className="tile-tools">
            {child && !card && (
              <button type="button" className="icon" aria-pressed={drilling} title={`Drill down to ${child.name.toLowerCase()}`} aria-label={`Drill down ${tile.title} to ${child.name.toLowerCase()}`} onClick={() => setDrilling(!drilling)}>⤓</button>
            )}
            {!card && !["table", "pivot"].includes(tile.chart) && (
              <button type="button" className="icon" aria-pressed={asTable} title={asTable ? "Show the chart" : "Show as a table"} aria-label={`Show ${tile.title} as a table`} onClick={() => setAsTable(!asTable)}>▤</button>
            )}
            <Popover label="⋯" className="icon" name={`More for ${tile.title}`} right>
              {(close) => (
                <>
                  <button type="button" className="item" onClick={() => { setDetails(true); close(); }}>Definition and data</button>
                  {onExport && <button type="button" className="item" onClick={() => { onExport(shown); close(); }}>Export this tile</button>}
                  {tile.chart === "pivot" && <button type="button" className="item" onClick={() => { setSwap(!swap); close(); }}>Swap rows and columns</button>}
                  {!card && original.length > 0 && (choices.length > 0 || breakdown) && (
                    <div style={{ padding: "6px 10px" }}>
                      <div className="muted small" style={{ marginBottom: 4 }}>Break down by</div>
                      <Select
                        aria-label={`Break down ${tile.title} by`} value={path.length ? "" : breakdown ?? ""} empty={dimensionName(original[position])}
                        options={choices.concat(catalog!.dimensions.filter((d) => d.slug === breakdown)).map((d) => ({ value: d.slug, label: d.name }))}
                        onChange={(value) => { setPath([]); setBreakdown(value || null); close(); }}
                      />
                    </div>
                  )}
                </>
              )}
            </Popover>
          </div>
        )}
      </div>
      <div className={table && !card ? "tile-body scroll" : "tile-body"}>
        {request.error && !result ? (
          <div className="empty"><p>{message(request.error)}</p><button type="button" className="link" onClick={() => request.refetch()}>Try again</button></div>
        ) : !result ? (
          <Bones height={card ? 60 : 180} />
        ) : empty ? (
          <div className="empty">No data for these filters. Try a longer period or clear a filter.</div>
        ) : card && result.card ? (
          <CardBody card={result.card} column={result.columns.find((c) => c.role === "measure")!} currency={currency} />
        ) : tile.chart === "pivot" ? (
          <PivotTable result={result} currency={currency} onPick={pick} pickLabel={drilling ? "Open" : undefined} swap={swap !== Boolean(tile.options.swap)} />
        ) : table ? (
          <ResultTable result={result} currency={currency} onPick={pick} pickLabel={drilling ? "Open" : undefined} />
        ) : (
          <Chart chart={tile.chart} title={tile.title} result={result} context={{ currency, selected }} onPick={pick} />
        )}
      </div>
      {notes.length > 0 && !card && <div className="tile-note">{notes.join(". ")}</div>}
      {card && notes.length > 0 && <span className="sr">{notes.join(". ")}</span>}
      {details && result && <Details title={tile.title} plan={plan} result={result} currency={currency} onClose={() => setDetails(false)} />}
    </section>
  );
}
