// PDF page. The export job puts the numbers in the page, and this draws the same tiles as the screen.
import { createRoot } from "react-dom/client";

import { Chart } from "../charts/Chart";
import { CardBody, PivotTable, ResultTable } from "../charts/Tables";
import type { Result } from "../lib/types";
import "../styles.css";

interface PrintTile {
  title: string;
  chart: string;
  options: Record<string, unknown>;
  result: Result | null;
  error: string;
}
interface PrintData {
  title: string;
  currency: string;
  filters: string[];
  asOf: string;
  summary: string[];
  summaryEngine: string;
  definitions: { name: string; formula: string; definition: string }[];
  tiles: PrintTile[];
}

declare global {
  interface Window {
    __BIHIVE_PRINT__?: PrintData;
    __BIHIVE_READY__?: boolean;
  }
}

function Page({ data }: { data: PrintData }) {
  return (
    <div style={{ fontFamily: "Arial, Helvetica, sans-serif", color: "#1B2A41", padding: 8 }}>
      <h1 style={{ color: "#0B3A75", fontSize: 22, margin: "0 0 4px" }}>{data.title}</h1>
      <p style={{ color: "#5B6B82", margin: "0 0 12px" }}>{data.filters.join(" · ")}{data.asOf ? ` · Data as of ${data.asOf}` : ""}</p>
      {data.summary.length > 0 && (
        <section style={{ marginBottom: 14 }}>
          <h2 style={{ color: "#0B3A75", fontSize: 15 }}>Summary</h2>
          <p style={{ color: "#5B6B82", fontSize: 12 }}>{data.summaryEngine === "built-in rules" ? "Written by built-in rules" : data.summaryEngine ? "Written by AI" : ""}</p>
          {data.summary.map((s) => <p key={s}>{s}</p>)}
        </section>
      )}
      {data.tiles.map((tile) => (
        <section key={tile.title} className="tile" style={{ breakInside: "avoid", marginBottom: 14, minHeight: tile.chart === "card" ? 110 : 260 }}>
          <div className="tile-head"><div className="titles"><h2>{tile.title}</h2></div></div>
          <div className="tile-body" style={{ minHeight: tile.chart === "card" ? 70 : 200 }}>
            {tile.error || !tile.result ? <p>{tile.error || "No data"}</p>
              : tile.chart === "card" && tile.result.card ? <CardBody card={tile.result.card} column={tile.result.columns.find((c) => c.role === "measure")!} currency={data.currency} />
              : tile.chart === "pivot" ? <PivotTable result={tile.result} currency={data.currency} swap={Boolean(tile.options.swap)} />
              : tile.chart === "table" || tile.chart === "text" ? (tile.chart === "text" ? <p>{String(tile.options.text ?? "")}</p> : <ResultTable result={tile.result} currency={data.currency} />)
              : <Chart chart={tile.chart} title={tile.title} result={tile.result} context={{ currency: data.currency, print: true }} height={200} />}
          </div>
        </section>
      ))}
      {data.definitions.length > 0 && (
        <section>
          <h2 style={{ color: "#0B3A75", fontSize: 15 }}>Definitions</h2>
          {data.definitions.map((d) => <p key={d.name}><span style={{ fontWeight: 700 }}>{d.name}.</span> {d.definition} Formula: {d.formula}</p>)}
        </section>
      )}
    </div>
  );
}

const data = window.__BIHIVE_PRINT__;
const root = document.getElementById("root");
if (data && root) {
  createRoot(root).render(<Page data={data} />);
  // Charts draw on the next frames. The printer waits for this flag.
  requestAnimationFrame(() => requestAnimationFrame(() => { window.__BIHIVE_READY__ = true; }));
} else {
  window.__BIHIVE_READY__ = true;
}
