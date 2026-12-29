// Small set of shared controls. Dialogs use the native element, which traps focus and closes on Escape.
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { message } from "../lib/api";

export function PageHead({ title, sub, children }: { title: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  useEffect(() => {
    if (typeof title === "string") document.title = `${title} · BIHive`;
  }, [title]);
  return (
    <header className="page-head">
      <div>
        <h1>{title}</h1>
        {sub && <p>{sub}</p>}
      </div>
      <div className="actions">{children}</div>
    </header>
  );
}

export function Field({ label, hint, error, children }: { label: string; hint?: ReactNode; error?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
      {error && <span className="bad" role="alert">{error}</span>}
    </label>
  );
}

export interface Option {
  value: string;
  label: string;
}

export function Select({ value, onChange, options, empty, ...rest }: { value: string; onChange: (value: string) => void; options: Option[]; empty?: string; disabled?: boolean; "aria-label"?: string }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)} {...rest}>
      {empty !== undefined && <option value="">{empty}</option>}
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

function useDismiss(open: boolean, close: () => void) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (event: MouseEvent) => !box.current?.contains(event.target as Node) && close();
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      close();
      box.current?.querySelector<HTMLElement>("button")?.focus();
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape, true);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape, true);
    };
  }, [open, close]);
  return box;
}

export function Popover({ label, className, right, children, name }: { label: ReactNode; className?: string; right?: boolean; name?: string; children: (close: () => void) => ReactNode }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const box = useDismiss(open, close);
  return (
    <div className="pop-wrap" ref={box}>
      <button type="button" className={className ?? "btn"} aria-expanded={open} aria-label={name} title={name} onClick={() => setOpen(!open)}>{label}</button>
      {open && <div className={right ? "pop right" : "pop"}>{children(close)}</div>}
    </div>
  );
}

/** Several values from a list that is loaded when the control opens. An empty choice means all. */
export function MultiPick({ value, onChange, options, load, all }: { value: string[]; onChange: (value: string[]) => void; options?: Option[]; load?: () => Promise<Option[]>; all: string }) {
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<Option[] | null>(options ?? null);
  const [search, setSearch] = useState("");
  const [problem, setProblem] = useState("");
  const close = useCallback(() => setOpen(false), []);
  const box = useDismiss(open, close);
  const source = options ?? list;
  useEffect(() => {
    if (!open || options || !load) return;
    let live = true;
    load().then((found) => live && setList(found), (error) => live && setProblem(message(error)));
    return () => {
      live = false;
    };
    // The list is loaded each time the control opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const names = new Map((source ?? []).map((o) => [o.value, o.label]));
  const shown = (source ?? []).filter((o) => o.label.toLowerCase().includes(search.toLowerCase()));
  const text = value.length === 0 ? all : value.length <= 2 ? value.map((v) => names.get(v) ?? v).join(", ") : `${value.length} selected`;
  return (
    <div className="pop-wrap" ref={box}>
      <button type="button" className="pick-button" aria-expanded={open} onClick={() => setOpen(!open)} title={text}>{text}</button>
      {open && (
        <div className="pop">
          {(source?.length ?? 0) > 8 && <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search" aria-label="Search values" autoFocus />}
          {problem && <p className="problem">{problem}</p>}
          {!source && !problem && <p className="muted small">Loading</p>}
          {source && !shown.length && <p className="muted small">Nothing found</p>}
          {shown.map((o) => (
            <label key={o.value} className="check item">
              <input type="checkbox" checked={value.includes(o.value)} onChange={(e) => onChange(e.target.checked ? [...value, o.value] : value.filter((v) => v !== o.value))} />
              {o.label}
            </label>
          ))}
          {value.length > 0 && <button type="button" className="link" onClick={() => onChange([])}>Clear</button>}
        </div>
      )}
    </div>
  );
}

export function Dialog({ title, onClose, children, foot, size = "" }: { title: string; onClose: () => void; children: ReactNode; foot?: ReactNode; size?: "" | "wide" | "drawer" }) {
  const box = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = box.current!;
    if (!dialog.open) dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={box} className={size} aria-labelledby={id}
      onCancel={(e) => { e.preventDefault(); onClose(); }}
      onMouseDown={(e) => e.target === box.current && onClose()}
    >
      <div className="dialog-head">
        <h2 id={id}>{title}</h2>
        <button type="button" className="icon" aria-label="Close" onClick={onClose}>✕</button>
      </div>
      <div className="dialog-body">{children}</div>
      {foot && <div className="dialog-foot">{foot}</div>}
    </dialog>
  );
}

export function Confirm({ title, text, action, danger, onClose, onConfirm }: { title: string; text: ReactNode; action: string; danger?: boolean; onClose: () => void; onConfirm: () => Promise<unknown> }) {
  const { busy, problem, run } = useTask();
  return (
    <Dialog title={title} onClose={onClose} foot={<>
      <button type="button" className="btn" onClick={onClose}>Cancel</button>
      <button type="button" className={danger ? "btn danger" : "btn main-action"} disabled={busy} onClick={() => run(onConfirm)}>{action}</button>
    </>}>
      <p>{text}</p>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

export function Tabs({ tabs, value, onChange, label }: { tabs: [string, ReactNode][]; value: string; onChange: (value: string) => void; label: string }) {
  const move = (step: number) => {
    const index = tabs.findIndex(([id]) => id === value);
    const [next] = tabs[(index + step + tabs.length) % tabs.length];
    onChange(next);
    requestAnimationFrame(() => document.getElementById(`tab-${next}`)?.focus());
  };
  return (
    <div className="tabs" role="tablist" aria-label={label} onKeyDown={(e) => (e.key === "ArrowRight" ? move(1) : e.key === "ArrowLeft" ? move(-1) : undefined)}>
      {tabs.map(([id, name]) => (
        <button key={id} id={`tab-${id}`} type="button" role="tab" aria-selected={id === value} tabIndex={id === value ? 0 : -1} onClick={() => onChange(id)}>{name}</button>
      ))}
    </div>
  );
}

export function Toggle({ value, onChange, options, label }: { value: string; onChange: (value: string) => void; options: Option[]; label: string }) {
  return (
    <div className="toggle" role="group" aria-label={label}>
      {options.map((o) => <button key={o.value} type="button" aria-pressed={o.value === value} onClick={() => onChange(o.value)}>{o.label}</button>)}
    </div>
  );
}

export function Check({ checked, onChange, children, disabled }: { checked: boolean; onChange: (checked: boolean) => void; children: ReactNode; disabled?: boolean }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>{children}</span>
    </label>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return <div className="empty"><h3>{title}</h3>{children}</div>;
}

export function Problem({ text, retry }: { text: string; retry?: () => void }) {
  return (
    <div className="note bad row" role="alert">
      <span className="grow">{text}</span>
      {retry && <button type="button" className="link" onClick={retry}>Try again</button>}
    </div>
  );
}

export function Bones({ height = 120 }: { height?: number }) {
  return <div className="bones" style={{ height }} role="status"><span className="sr">Loading</span></div>;
}

/** Shows loading, a problem or the content of one request. */
export function Loaded<T>({ request, height, children }: { request: { data: T | undefined; error: unknown; refetch: () => unknown }; height?: number; children: (data: T) => ReactNode }) {
  if (request.data !== undefined) return <>{children(request.data)}</>;
  if (request.error) return <Problem text={message(request.error)} retry={() => request.refetch()} />;
  return <Bones height={height} />;
}

export function useTask() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const run = useCallback(async (work: () => Promise<unknown>) => {
    setBusy(true);
    setProblem("");
    try {
      await work();
      return true;
    } catch (error) {
      setProblem(message(error));
      return false;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, problem, run, setProblem };
}

interface Toast {
  id: number;
  text: string;
  link?: [string, string];
  bad?: boolean;
}

const ToastContext = createContext<(text: string, options?: { link?: [string, string]; bad?: boolean }) => void>(() => {});
export const useToast = () => useContext(ToastContext);

export function Toasts({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const show = useCallback((text: string, options: { link?: [string, string]; bad?: boolean } = {}) => {
    const id = Date.now() + Math.random();
    setItems((list) => [...list.slice(-3), { id, text, ...options }]);
    setTimeout(() => setItems((list) => list.filter((t) => t.id !== id)), options.bad ? 9000 : 6000);
  }, []);
  return (
    <ToastContext.Provider value={show}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={t.bad ? "toast bad" : "toast"}>
            <span>{t.text}</span>
            {t.link && <Link to={t.link[1]}>{t.link[0]}</Link>}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}
