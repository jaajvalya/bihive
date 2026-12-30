import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { api, message } from "./lib/api";
import { formatCell } from "./lib/format";
import { useMe } from "./lib/hooks";
import type { Column, Row } from "./lib/types";

interface Form {
  measures: string[];
  breakdowns: string[];
  period: { last?: number; unit?: string; start?: string; end?: string };
  compare?: boolean;
  filters?: { term: string; op?: string; value: unknown }[];
  chart?: string;
}

interface Answer {
  reply: string;
  engine: string;
  notes: string[];
  choices: { slug: string; label: string }[];
  form: Form | null;
  table: { columns: Column[]; rows: Row[]; more: boolean } | null;
  link: string | null;
}

interface Turn {
  who: "you" | "aura";
  text: string;
  answer?: Answer;
}

const START: Turn = {
  who: "aura",
  text: "Ask me about a KPI, a KRI, or a measure. I answer only from numbers you are allowed to see.",
};

export function AskAura() {
  const me = useMe();
  const go = useNavigate();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [turns, setTurns] = useState<Turn[]>([START]);
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    if (!open) return;
    input.current?.focus();
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [open]);

  useEffect(() => {
    box.current?.scrollTo(0, box.current.scrollHeight);
  }, [turns, open]);

  const ask = async (question: string) => {
    const said = question.trim();
    if (said.length < 2 || busy) return;
    setText("");
    setTurns((now) => [...now, { who: "you", text: said }]);
    setBusy(true);
    try {
      const answer = await api.post<Answer>("/aura", { text: said });
      setTurns((now) => [...now, { who: "aura", text: answer.reply, answer }]);
    } catch (error) {
      setTurns((now) => [...now, { who: "aura", text: message(error) }]);
    } finally {
      setBusy(false);
      input.current?.focus();
    }
  };

  const report = async (answer: Answer, question: string) => {
    if (!answer.form) return;
    setBusy(true);
    try {
      const made = await api.post<{ id: string }>("/reports", { form: answer.form, text: question, title: "" });
      setOpen(false);
      go(`/reports/${made.id}`);
    } catch (error) {
      setTurns((now) => [...now, { who: "aura", text: message(error) }]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="aura">
      {open && (
        <section className="aura-panel" role="dialog" aria-label="Ask Aura">
          <header className="aura-head">
            <div>
              <h2>Ask Aura</h2>
              <p>Answers from approved numbers only</p>
            </div>
            <button type="button" className="icon" aria-label="Close Ask Aura" onClick={() => setOpen(false)}>×</button>
          </header>
          <div className="aura-log" ref={box}>
            {turns.map((turn, index) => (
              <div key={index} className={turn.who === "you" ? "aura-turn you" : "aura-turn"}>
                <div className="aura-who">{turn.who === "you" ? me.name : "Aura"}</div>
                <p>{turn.text}</p>
                {turn.answer?.notes.map((note) => <p key={note} className="muted small">{note}</p>)}
                {turn.answer?.table && turn.answer.table.rows.length > 0 && (
                  <div className="scroll">
                    <table className="data">
                      <thead><tr>{turn.answer.table.columns.map((column) => <th key={column.key} className={column.role === "measure" ? "num" : undefined}>{column.label}</th>)}</tr></thead>
                      <tbody>
                        {turn.answer.table.rows.map((row, n) => (
                          <tr key={n}>{turn.answer!.table!.columns.map((column) => <td key={column.key} className={column.role === "measure" ? "num" : undefined}>{formatCell(row[column.key], column, me.rules.currency)}</td>)}</tr>
                        ))}
                      </tbody>
                    </table>
                    {turn.answer.table.more && <p className="muted small">More rows are in the full report.</p>}
                  </div>
                )}
                {turn.answer && turn.answer.choices.length > 0 && (
                  <div className="row">
                    {turn.answer.choices.map((choice) => (
                      <button key={choice.slug} type="button" className="btn small" disabled={busy} onClick={() => ask(choice.label)}>{choice.label}</button>
                    ))}
                  </div>
                )}
                {turn.answer?.form && (
                  <div className="row">
                    {turn.answer.link && <Link to={turn.answer.link} onClick={() => setOpen(false)}>Open the definition</Link>}
                    <button type="button" className="btn small" disabled={busy} onClick={() => report(turn.answer!, turns[index - 1]?.text ?? "")}>Open full report</button>
                  </div>
                )}
              </div>
            ))}
            {busy && <p className="muted small" role="status">Aura is reading the numbers</p>}
          </div>
          <form className="aura-ask" onSubmit={(event) => { event.preventDefault(); void ask(text); }}>
            <label className="sr" htmlFor="aura-question">Ask Aura</label>
            <textarea id="aura-question" ref={input} rows={2} maxLength={1000} value={text} placeholder="For example: scrap rate by plant" onChange={(e) => setText(e.target.value)} onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey) {
                event.preventDefault();
                void ask(text);
              }
            }} />
            <button type="submit" className="btn main-action" disabled={busy || text.trim().length < 2}>Ask</button>
          </form>
        </section>
      )}
      <button type="button" className="aura-launch" aria-expanded={open} aria-label={open ? "Close Ask Aura" : "Ask Aura"} onClick={() => setOpen(!open)}>
        {open ? "×" : "Ask Aura"}
      </button>
    </div>
  );
}
