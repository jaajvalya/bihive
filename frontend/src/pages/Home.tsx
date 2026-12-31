import { lazy, Suspense } from "react";
import { Link } from "react-router-dom";

import { formatValue, when } from "../lib/format";
import { useCan, useLoad, useMe } from "../lib/hooks";
import type { BoardSummary, Indicator, Report } from "../lib/types";
import { StateBadge, StatusBadge } from "../ui/status";
import { Bones, Empty, Loaded, PageHead } from "../ui/ui";

const TokenUsage = lazy(async () => ({ default: (await import("./TokenUsage")).TokenUsage }));

interface HomeData {
  dashboards: BoardSummary[];
  reports: Report[];
  recommendations: number;
}

const ORDER = { critical: 0, watch: 1, on_target: 2, none: 3 };

export function Home() {
  const me = useMe();
  const can = useCan();
  const home = useLoad<HomeData>(["home"], "/home");
  const indicators = useLoad<{ items: Indicator[] }>(["indicators"], "/indicators", { enabled: can("glossary.view") });
  const hour = new Date().getHours();
  const watched = (indicators.data?.items ?? []).filter((i) => i.state === "approved" && i.status && i.status !== "none").sort((a, b) => ORDER[a.status!] - ORDER[b.status!]);
  const late = watched.filter((i) => i.status !== "on_target").length;
  return (
    <>
      <PageHead title={`Good ${hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening"}, ${me.name.split(" ")[0]}`} sub={indicators.data ? (late ? `${late} of ${watched.length} indicators need attention` : "All indicators are on target") : undefined}>
        {can("reports.request") && <Link className="btn outline" to="/reports">Ask for a report</Link>}
        {can("dashboards.create") && <Link className="btn main-action" to="/dashboards/new">New dashboard</Link>}
      </PageHead>
      <div className="cols wide-left">
        <section className="card">
          <div className="row between"><h2>KPIs and KRIs</h2><Link to="/indicators">See all</Link></div>
          <Loaded request={indicators} height={300}>
            {() => watched.length ? (
              <table className="data" style={{ marginTop: 10 }}>
                <thead><tr><th>Indicator</th><th className="num">Latest</th><th className="num">Target</th><th>Status</th></tr></thead>
                <tbody>{watched.slice(0, 9).map((i) => {
                  const target = i.targets.find((t) => !t.dimension);
                  return (
                    <tr key={i.key}>
                      <th scope="row"><Link to={`/indicators/${i.key}`}>{i.name}</Link></th>
                      <td className="num">{formatValue(i.value, i.unit, me.rules.currency)}</td>
                      <td className="num">{target ? formatValue(target.target, i.unit, me.rules.currency) : "Not set"}</td>
                      <td><StatusBadge status={i.status!} /></td>
                    </tr>
                  );
                })}</tbody>
              </table>
            ) : <Empty title="No indicators have a status yet">Approved KPIs and KRIs with a target show here.</Empty>}
          </Loaded>
        </section>
        <div className="stack">
          <section className="card">
            <div className="row between"><h2>Dashboards</h2><Link to="/dashboards">See all</Link></div>
            <Loaded request={home}>
              {(data) => data.dashboards.length ? (
                <ul className="list">{data.dashboards.map((b) => (
                  <li key={b.id} className="entry"><span className="grow"><Link className="strong" to={`/dashboards/${b.id}`}>{b.name}</Link><br /><span className="muted small">{b.domain ? `${b.domain}, ` : ""}updated {when(b.updated_at)}</span></span>{b.favourite && <span title="Favourite" aria-label="Favourite">★</span>}</li>
                ))}</ul>
              ) : <Empty title="No dashboards yet">Dashboards shared with you show here.</Empty>}
            </Loaded>
          </section>
          {can("recommendations.use") && home.data && home.data.recommendations > 0 && (
            <section className="card"><h2>Recommendations</h2><p style={{ margin: "8px 0" }}>{home.data.recommendations} suggested reports are waiting for you.</p><Link to="/recommendations">Look at them</Link></section>
          )}
          {can("reports.request") && (home.data?.reports.length ?? 0) > 0 && (
            <section className="card">
              <div className="row between"><h2>My latest reports</h2><Link to="/reports">See all</Link></div>
              <ul className="list">{home.data!.reports.map((r) => <li key={r.id} className="entry"><Link className="grow" to={`/reports/${r.id}`}>{r.title}</Link><StateBadge state={r.status} /></li>)}</ul>
            </section>
          )}
        </div>
      </div>
      {can("logs.read") && <Suspense fallback={<Bones height={280} />}><TokenUsage /></Suspense>}
    </>
  );
}
