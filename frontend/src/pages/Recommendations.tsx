import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { TileGrid } from "../board/TileGrid";
import { api } from "../lib/api";
import { useCan, useLoad, useReload } from "../lib/hooks";
import type { Dataset, TileData } from "../lib/types";
import { Dialog, Empty, Field, Loaded, PageHead, Problem, Select, useTask, useToast } from "../ui/ui";

interface Offer {
  id: string;
  title: string;
  question: string;
  reason: string;
  content: { tiles: TileData[]; warnings: string[] };
  engine: string;
  dataset_id: string;
}

export function Recommendations() {
  const can = useCan();
  const go = useNavigate();
  const toast = useToast();
  const reload = useReload();
  const datasets = useLoad<{ items: Dataset[] }>(["datasets"], "/datasets");
  const offers = useLoad<{ items: Offer[] }>(["recommendations"], "/recommendations");
  const [dataset, setDataset] = useState("");
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<Offer | null>(null);
  const [refused, setRefused] = useState<Offer | null>(null);
  const [reason, setReason] = useState("");
  const { busy, problem, run } = useTask();

  const find = () => run(async () => {
    setNote("");
    const found = await api.post<{ note?: string }>("/recommendations", { dataset_id: dataset });
    setNote(found.note ?? "");
    await reload("recommendations", "home");
  });
  const accept = (offer: Offer) => run(async () => {
    const made = await api.post<{ kind: string; id: string }>(`/recommendations/${offer.id}/accept`);
    await reload("recommendations", "dashboards", "reports", "home");
    toast(made.kind === "dashboard" ? "Added as a draft dashboard" : "Saved in your reports");
    go(made.kind === "dashboard" ? `/dashboards/${made.id}?draft=1` : `/reports/${made.id}`);
  });
  const dismiss = (offer: Offer) => run(async () => {
    await api.post(`/recommendations/${offer.id}/dismiss`, { reason });
    setRefused(null);
    setReason("");
    await reload("recommendations", "home");
    toast("Dismissed. It will not be suggested again.");
  });
  const shown = offers.data?.items.filter((o) => !dataset || o.dataset_id === dataset) ?? [];
  const name = (id: string) => datasets.data?.items.find((d) => d.id === id)?.label ?? "";
  return (
    <>
      <PageHead title="Recommendations" sub="Suggested reports, built only from approved terms and data you can see" />
      <div className="card filters" style={{ marginBottom: 16 }}>
        <Field label="Dataset"><Select value={dataset} onChange={setDataset} empty="All datasets" options={(datasets.data?.items ?? []).map((d) => ({ value: d.id, label: d.label }))} /></Field>
        <button type="button" className="btn main-action" disabled={busy || !dataset} onClick={find}>{busy ? "Looking at the data" : "Suggest reports"}</button>
        {!dataset && <span className="muted" style={{ alignSelf: "center" }}>Choose a dataset to get new suggestions</span>}
      </div>
      {problem && <Problem text={problem} />}
      {note && <div className="note" style={{ marginBottom: 16 }} role="status">{note}</div>}
      <Loaded request={offers} height={300}>
        {() => shown.length ? (
          <div className="cols two">
            {shown.map((o) => (
              <article key={o.id} className="card board-card">
                <h2>{o.title}</h2>
                <p>{o.question}</p>
                <p className="muted small">{o.reason}</p>
                <p className="muted small">{name(o.dataset_id)}, {o.content.tiles.length} tiles. {o.engine === "built-in rules" ? "Suggested by built-in rules" : "Suggested by AI"}</p>
                {o.content.warnings?.map((w) => <p key={w} className="note watch small">{w}</p>)}
                <div className="row" style={{ marginTop: "auto", paddingTop: 8 }}>
                  <button type="button" className="btn outline small" onClick={() => setPreview(o)}>Preview</button>
                  <button type="button" className="btn small" disabled={busy} onClick={() => accept(o)}>{can("dashboards.create") ? "Add as dashboard" : "Save as report"}</button>
                  <button type="button" className="link push" onClick={() => setRefused(o)}>Not useful</button>
                </div>
              </article>
            ))}
          </div>
        ) : <Empty title="No suggestions yet">Choose a dataset and BIHive will suggest useful reports from it.</Empty>}
      </Loaded>
      {preview && (
        <Dialog title={preview.title} size="wide" onClose={() => setPreview(null)} foot={<button type="button" className="btn main-action" disabled={busy} onClick={() => accept(preview)}>{can("dashboards.create") ? "Add as dashboard" : "Save as report"}</button>}>
          <p>{preview.question}</p>
          <div style={{ background: "var(--page)", padding: "1px 14px 14px", borderRadius: 8 }}><TileGrid tiles={preview.content.tiles} /></div>
        </Dialog>
      )}
      {refused && (
        <Dialog title="Not useful" onClose={() => setRefused(null)} foot={<button type="button" className="btn main-action" disabled={busy} onClick={() => dismiss(refused)}>Dismiss suggestion</button>}>
          <Field label="What is wrong with it? (optional)"><textarea value={reason} maxLength={500} onChange={(e) => setReason(e.target.value)} /></Field>
        </Dialog>
      )}
    </>
  );
}
