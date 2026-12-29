import { formatCell, formatChange, formatValue } from "../lib/format";
import type { Card, Column, Result, Row } from "../lib/types";
import { StatusBadge } from "../ui/status";
import { split, type Mark } from "./options";

interface TableProps {
  result: Result;
  currency: string;
  onPick?: (mark: Mark) => void;
  pickLabel?: string;
  limit?: number;
}

function Pickable({ column, value, onPick, label, currency }: { column: Column; value: unknown; onPick?: (m: Mark) => void; label?: string; currency: string }) {
  const text = formatCell(value, column, currency);
  if (!onPick || column.role !== "dimension" || value === null) return <>{text}</>;
  return (
    <button type="button" className="cell-button" title={`${label ?? "Filter page by"} ${text}`} onClick={() => onPick({ term: column.key, label: column.label, value: String(value) })}>
      {text}
    </button>
  );
}

export function ResultTable({ result, currency, onPick, pickLabel, limit = 1000 }: TableProps) {
  return (
    <table className="data">
      <thead>
        <tr>{result.columns.map((c) => <th key={c.key} scope="col" className={c.role === "measure" ? "num" : ""}>{c.label}</th>)}</tr>
      </thead>
      <tbody>
        {result.rows.slice(0, limit).map((row, index) => (
          <tr key={index}>
            {result.columns.map((c, position) =>
              position === 0 && c.role !== "measure" ? (
                <th key={c.key} scope="row"><Pickable column={c} value={row[c.key]} onPick={onPick} label={pickLabel} currency={currency} /></th>
              ) : (
                <td key={c.key} className={c.role === "measure" ? "num" : ""}><Pickable column={c} value={row[c.key]} onPick={onPick} label={pickLabel} currency={currency} /></td>
              ),
            )}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Rows by columns. With time across the top, a last column shows the change from first to last. */
export function PivotTable({ result, currency, onPick, pickLabel, swap }: TableProps & { swap?: boolean }) {
  const { dims, measures } = split(result);
  if (dims.length < 2) return <ResultTable result={result} currency={currency} onPick={onPick} pickLabel={pickLabel} />;
  const [down, across] = swap ? [dims[1], dims[0]] : [dims[0], dims[1]];
  const list = (d: Column) => [...new Set(result.rows.map((r) => r[d.key]))].sort((a, b) => String(a ?? "").localeCompare(String(b ?? "")));
  const [rows, columns] = [list(down), list(across)];
  const cell = new Map<string, Row>();
  for (const row of result.rows) cell.set(`${row[down.key]}\u0000${row[across.key]}`, row);
  const change = across.role === "time" && measures.length === 1 && columns.length > 1;
  const m = measures[0];
  return (
    <table className="data">
      <thead>
        {measures.length > 1 && (
          <tr>
            <th />
            {columns.map((c) => <th key={String(c)} scope="colgroup" colSpan={measures.length} className="num">{formatCell(c, across)}</th>)}
          </tr>
        )}
        <tr>
          <th scope="col">{down.label}</th>
          {columns.flatMap((c) => measures.map((item) => <th key={`${c}${item.key}`} scope="col" className="num">{measures.length > 1 ? item.label : formatCell(c, across)}</th>))}
          {change && <th scope="col" className="num">Change</th>}
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const values = columns.map((c) => cell.get(`${r}\u0000${c}`)?.[m.key] as number | null | undefined);
          const [first, last] = [values.find((v) => typeof v === "number"), values.findLast((v) => typeof v === "number")];
          return (
            <tr key={String(r)}>
              <th scope="row"><Pickable column={down} value={r} onPick={onPick} label={pickLabel} currency={currency} /></th>
              {columns.flatMap((c) => measures.map((item) => <td key={`${c}${item.key}`} className="num">{formatCell(cell.get(`${r}\u0000${c}`)?.[item.key] ?? null, item, currency)}</td>))}
              {change && (
                <td className="num">
                  {typeof first === "number" && typeof last === "number" && first !== last ? `${last > first ? "▲" : "▼"} ${formatChange(last, first, m.unit ?? "")}` : "No change"}
                </td>
              )}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

export function CardBody({ card, column, currency }: { card: Card; column: Column; currency: string }) {
  const unit = column.unit ?? "";
  const risk = column.indicator_kind === "KRI";
  const moved = card.value !== null && card.previous !== null && card.previous !== undefined && card.value !== card.previous;
  return (
    <div className="kpi">
      <div className="kpi-value">{formatValue(card.value, unit, currency)}</div>
      {moved && (
        <div className="kpi-change">
          {card.value! > card.previous! ? "▲" : "▼"} {formatChange(card.value!, card.previous!, unit)} from the period before
        </div>
      )}
      <div className="kpi-foot">
        <span className="muted">{card.target !== null && card.target !== undefined ? `${risk ? "Early warning" : "Target"} ${formatValue(card.target, unit, currency)}` : "No target set"}</span>
        <StatusBadge status={card.status} />
      </div>
    </div>
  );
}
