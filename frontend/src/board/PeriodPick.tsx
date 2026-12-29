import { useState } from "react";

import { periodText } from "../lib/format";
import type { Period } from "../lib/types";
import { Dialog, Field, Select } from "../ui/ui";

const CHOICES: Period[] = [
  { last: 1, unit: "month" }, { last: 3, unit: "month" }, { last: 6, unit: "month" }, { last: 12, unit: "month" }, { last: 24, unit: "month" },
  { last: 30, unit: "day" }, { last: 4, unit: "quarter" }, { last: 8, unit: "quarter" }, { last: 1, unit: "year" },
];
const keyOf = (p: Period) => (p.start ? "custom" : `${p.last}-${p.unit}`);

export function PeriodPick({ value, onChange }: { value: Period | null; onChange: (value: Period) => void }) {
  const [custom, setCustom] = useState(false);
  const [start, setStart] = useState(value?.start ?? "");
  const [end, setEnd] = useState(value?.end ?? "");
  const list = value && !CHOICES.some((c) => keyOf(c) === keyOf(value)) ? [value, ...CHOICES] : CHOICES;
  return (
    <>
      <Select
        aria-label="Period" value={value ? keyOf(value) : ""}
        onChange={(key) => (key === "other" ? setCustom(true) : onChange(list.find((c) => keyOf(c) === key)!))}
        options={[...list.map((c) => ({ value: keyOf(c), label: periodText(c) })), { value: "other", label: "Choose dates" }]}
      />
      {custom && (
        <Dialog title="Choose dates" onClose={() => setCustom(false)} foot={
          <button type="button" className="btn main-action" disabled={!start || !end || start > end} onClick={() => { onChange({ start, end }); setCustom(false); }}>Use these dates</button>
        }>
          <div className="cols two">
            <Field label="First day"><input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
            <Field label="Last day" error={start && end && start > end ? "The last day is before the first day" : undefined}><input type="date" value={end} onChange={(e) => setEnd(e.target.value)} /></Field>
          </div>
        </Dialog>
      )}
    </>
  );
}
