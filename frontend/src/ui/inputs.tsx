import { useId, useState } from "react";

import { useCatalog, useLoad } from "../lib/hooks";
import type { Term } from "../lib/types";

/** People type 2.1 for a percent. BIHive keeps it as 0.021. */
export function toStored(text: string, unit: string): number | null {
  const number = Number(text.replaceAll(",", "").replace("%", "").trim());
  if (text.trim() === "" || Number.isNaN(number)) return null;
  return unit === "percent" ? Number((number / 100).toPrecision(12)) : number;
}

export function toTyped(value: number | null | undefined, unit: string): string {
  if (value === null || value === undefined) return "";
  return String(unit === "percent" ? Number((value * 100).toPrecision(12)) : value);
}

export function ValueInput({ value, unit, onChange, ...rest }: { value: number | null; unit: string; onChange: (value: number | null) => void; "aria-label"?: string; placeholder?: string }) {
  const [text, setText] = useState<string | null>(null);
  return (
    <span className="affix" data-unit={unit === "percent" ? "%" : ""}>
      <input
        inputMode="decimal" value={text ?? toTyped(value, unit)} {...rest} onBlur={() => setText(null)}
        onChange={(e) => { setText(e.target.value); onChange(toStored(e.target.value, unit)); }}
      />
    </span>
  );
}

export function DomainInput({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const id = useId();
  const terms = useLoad<{ items: Term[] }>(["terms", "all"], "/terms", { stale: 60_000 });
  const domains = [...new Set(terms.data?.items.map((t) => t.domain).filter(Boolean))].sort();
  return (
    <>
      <input list={id} value={value} maxLength={100} onChange={(e) => onChange(e.target.value)} />
      <datalist id={id}>{domains.map((d) => <option key={d} value={d} />)}</datalist>
    </>
  );
}

/** Name of a term or indicator for a slug, for lists that only store slugs. */
export function useNames() {
  const catalog = useCatalog();
  return (slug: string) =>
    [...(catalog.data?.indicators ?? []), ...(catalog.data?.measures ?? []), ...(catalog.data?.dimensions ?? [])].find((i) => i.slug === slug)?.name ??
    slug.replaceAll("_", " ").replace(/^./, (c) => c.toUpperCase());
}
