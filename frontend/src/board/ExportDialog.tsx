import { useState } from "react";

import { api } from "../lib/api";
import { useReload } from "../lib/hooks";
import { Dialog, Field, Problem, Select, useTask, useToast } from "../ui/ui";
import type { Shown } from "./Tile";

const FORMATS: [string, string, string][] = [
  ["pdf", "PDF", "Looks like the page, ready to print"],
  ["pptx", "PowerPoint", "One slide for each tile, with charts you can edit"],
  ["xlsx", "Excel", "One sheet for each tile, with numbers you can use"],
  ["csv", "CSV", "One table as plain text"],
];

interface Props {
  title: string;
  tiles: Shown[];
  filters: string[];
  summary?: { sentences: string[]; engine: string } | null;
  onClose: () => void;
}

export function ExportDialog({ title, tiles, filters, summary, onClose }: Props) {
  const data = tiles.filter((t) => t.plan);
  const [format, setFormat] = useState("pdf");
  const [paper, setPaper] = useState("Letter");
  const [which, setWhich] = useState("0");
  const { busy, problem, run } = useTask();
  const toast = useToast();
  const reload = useReload();
  const start = () =>
    run(async () => {
      const chosen = format === "csv" ? [data[Number(which)]] : tiles;
      await api.post("/exports", {
        title: format === "csv" ? chosen[0].title : title, format, paper, tiles: chosen, filters,
        summary: summary?.sentences ?? [], summary_engine: summary?.engine ?? "",
      });
      await reload("exports");
      toast("Your file is being made. You will get a notice when it is ready.", { link: ["Open Downloads", "/downloads"] });
      onClose();
    });
  return (
    <Dialog title={`Export ${title}`} onClose={onClose} foot={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className="btn main-action" disabled={busy} onClick={start}>Create file</button>
    </>}>
      <fieldset className="stack tight">
        <legend>Format</legend>
        {FORMATS.map(([id, name, text]) => (
          <label key={id} className="check">
            <input type="radio" name="format" checked={format === id} onChange={() => setFormat(id)} />
            <span><span className="strong">{name}</span> <span className="muted">{text}</span></span>
          </label>
        ))}
      </fieldset>
      {format === "pdf" && <Field label="Paper size"><Select value={paper} onChange={setPaper} options={["Letter", "A4"].map((p) => ({ value: p, label: p }))} /></Field>}
      {format === "csv" && data.length > 1 && <Field label="Table"><Select value={which} onChange={setWhich} options={data.map((t, i) => ({ value: String(i), label: t.title }))} /></Field>}
      <p className="muted">The file uses the filters on screen: {filters.join("; ") || "none"}. It is kept for 7 days.</p>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}
