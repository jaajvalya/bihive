import { useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, Navigate, NavLink, Outlet, Route, Routes, useLocation, useNavigate } from "react-router-dom";

import { api, session } from "./lib/api";
import { initials, when } from "./lib/format";
import { MeContext, useCan, useLoad, useMe } from "./lib/hooks";
import type { Me } from "./lib/types";
import { AskAura } from "./AskAura";
import { Home } from "./pages/Home";
import { Login } from "./pages/Login";
import { Icon, type IconName } from "./ui/icons";
import { Bones, Dialog, Empty, Popover, Problem, useToast } from "./ui/ui";

// Screens load when they are first opened, so sign-in and Home stay fast.
const page = <T extends string>(load: () => Promise<Record<T, React.ComponentType>>, name: T) => lazy(async () => ({ default: (await load())[name] }));
const Library = page(() => import("./pages/Library"), "Library");
const BoardView = page(() => import("./pages/BoardView"), "BoardView");
const Editor = page(() => import("./pages/Editor"), "Editor");
const Recommendations = page(() => import("./pages/Recommendations"), "Recommendations");
const Indicators = page(() => import("./pages/Indicators"), "Indicators");
const IndicatorPage = page(() => import("./pages/IndicatorPage"), "IndicatorPage");
const Builder = page(() => import("./pages/Builder"), "Builder");
const Glossary = page(() => import("./pages/Glossary"), "Glossary");
const Reports = page(() => import("./pages/Reports"), "Reports");
const Instructions = page(() => import("./pages/Instructions"), "Instructions");
const Downloads = page(() => import("./pages/Downloads"), "Downloads");
const Connections = page(() => import("./pages/Connections"), "Connections");
const ConnectionPage = page(() => import("./pages/ConnectionPage"), "ConnectionPage");
const Admin = page(() => import("./pages/Admin"), "Admin");
const Logs = page(() => import("./pages/Logs"), "Logs");

const NAV: [string, string, string, IconName][] = [
  ["/", "Home", "dashboards.view", "home"],
  ["/dashboards", "Dashboards", "dashboards.view", "dashboard"],
  ["/recommendations", "Recommendations", "recommendations.use", "bulb"],
  ["/indicators", "KPIs and KRIs", "glossary.view", "activity"],
  ["/glossary", "Glossary", "glossary.view", "book"],
  ["/reports", "Ad hoc reports", "reports.request", "report"],
  ["/instructions", "Instructions", "instructions.use", "sliders"],
];
const PLATFORM: [string, string, string, IconName][] = [
  ["/connections", "Connections", "platform.manage", "plug"],
  ["/admin", "Admin", "platform.manage", "users"],
  ["/logs", "Logs", "logs.read", "list"],
];

function Allow({ need, children }: { need: string; children: ReactNode }) {
  return useCan()(need) ? children : <Empty title="You do not have access to this page">Ask your administrator for the right role.</Empty>;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<Shell />}>
        <Route index element={<Start />} />
        <Route path="dashboards" element={<Allow need="dashboards.view"><Library /></Allow>} />
        <Route path="dashboards/new" element={<Allow need="dashboards.create"><Editor /></Allow>} />
        <Route path="dashboards/:id" element={<Allow need="dashboards.view"><BoardView /></Allow>} />
        <Route path="dashboards/:id/edit" element={<Allow need="dashboards.create"><Editor /></Allow>} />
        <Route path="recommendations" element={<Allow need="recommendations.use"><Recommendations /></Allow>} />
        <Route path="indicators" element={<Allow need="glossary.view"><Indicators /></Allow>} />
        <Route path="indicators/new" element={<Allow need="indicators.define"><Builder /></Allow>} />
        <Route path="indicators/:key" element={<Allow need="glossary.view"><IndicatorPage /></Allow>} />
        <Route path="indicators/:key/edit" element={<Allow need="indicators.define"><Builder /></Allow>} />
        <Route path="glossary" element={<Allow need="glossary.view"><Glossary /></Allow>} />
        <Route path="reports" element={<Allow need="reports.request"><Reports /></Allow>} />
        <Route path="reports/:id" element={<Allow need="reports.request"><Reports /></Allow>} />
        <Route path="instructions" element={<Allow need="instructions.use"><Instructions /></Allow>} />
        <Route path="downloads" element={<Allow need="exports.create"><Downloads /></Allow>} />
        <Route path="connections" element={<Allow need="platform.manage"><Connections /></Allow>} />
        <Route path="connections/:id" element={<Allow need="platform.manage"><ConnectionPage /></Allow>} />
        <Route path="admin" element={<Allow need="platform.manage"><Admin /></Allow>} />
        <Route path="logs" element={<Allow need="logs.read"><Logs /></Allow>} />
        <Route path="*" element={<Empty title="This page does not exist"><Link to="/">Go to Home</Link></Empty>} />
      </Route>
    </Routes>
  );
}

/** Auditors have no dashboards, so their first page is Logs. */
function Start() {
  const can = useCan();
  return can("dashboards.view") ? <Home /> : <Navigate to={can("logs.read") ? "/logs" : "/downloads"} replace />;
}

function Shell() {
  const client = useQueryClient();
  const go = useNavigate();
  const place = useLocation();
  const me = useLoad<Me>(["me"], "/me", { stale: 60_000 });
  const main = useRef<HTMLElement>(null);

  useEffect(() => {
    session.onSignedOut = () => {
      const signedIn = client.getQueryData(["me"]) !== undefined;
      client.clear();
      go(signedIn ? "/login?problem=expired" : "/login", { replace: true });
    };
  }, [client, go]);
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [place.pathname]);

  if (me.data) session.csrf = me.data.csrf_token;
  if (me.error && !me.data) return <main className="login"><Problem text="BIHive could not be loaded." retry={() => me.refetch()} /></main>;
  if (!me.data) return <main className="login"><Bones height={80} /></main>;
  const data = me.data;
  const item = ([to, name, , icon]: [string, string, string, IconName]) => (
    <NavLink key={to} to={to} end={to === "/"}>
      <Icon name={icon} />
      <span>{name}</span>
    </NavLink>
  );
  const platform = PLATFORM.filter(([, , need]) => data.permissions.includes(need));
  return (
    <MeContext.Provider value={data}>
      <a className="skip" href="#main" onClick={() => main.current?.focus()}>Skip to content</a>
      <div className="shell">
        <aside className="side">
          <Link to="/" className="brand" aria-label="BIHive home">
            <img className="brand-logo" src="/bihive-logo-header.png" alt="BIHive" />
          </Link>
          <nav aria-label="Main">
            {NAV.filter(([, , need]) => data.permissions.includes(need)).map(item)}
            {platform.length > 0 && <div className="nav-platform">{platform.map(item)}</div>}
          </nav>
          <div className="side-foot">{data.settings.logo_text}</div>
        </aside>
        <div className="workspace">
          <Top />
          {data.preview && <PreviewBanner />}
          <Crumbs />
          <main id="main" className="main" tabIndex={-1} ref={main} style={{ outline: "none" }}>
            <Suspense fallback={<Bones height={300} />}><Outlet /></Suspense>
          </main>
        </div>
      </div>
      {data.permissions.includes("reports.request") && <AskAura />}
      <IdleWarning minutes={data.settings.session_idle_minutes} />
    </MeContext.Provider>
  );
}

function Crumbs() {
  const place = useLocation();
  const pages = [...NAV, ...PLATFORM, ["/downloads", "Downloads", "exports.create", "download"] as [string, string, string, IconName]];
  const current = pages.find(([to]) => to !== "/" && (place.pathname === to || place.pathname.startsWith(`${to}/`)));
  if (!current) return null;
  return (
    <nav className="crumbs-bar" aria-label="Breadcrumb">
      <ol>
        <li><Link to="/">Home</Link></li>
        <li><span aria-current="page">{current[1]}</span></li>
      </ol>
    </nav>
  );
}

function PreviewBanner() {
  const me = useMe();
  const client = useQueryClient();
  const stop = async () => {
    await api.post("/me/preview", { user_id: null });
    client.clear();
    location.assign("/admin");
  };
  return (
    <div className="banner" role="status">
      You are seeing BIHive as {me.name}. Nothing can be changed.
      <button type="button" className="push" onClick={stop}>End preview</button>
    </div>
  );
}

interface Hit { type: string; name: string; link: string }
interface Notice { id: string; kind: string; title: string; body: string; link: string; created_at: string; read_at: string | null }

function Top() {
  const me = useMe();
  const can = useCan();
  const client = useQueryClient();
  const leave = async () => {
    await api.post("/auth/logout").catch(() => {});
    client.clear();
    location.assign("/login");
  };
  return (
    <header className="top">
      <div className="top-rest">
        {can("dashboards.view") && <Search />}
        <div className="right">
          <Notices />
          <Popover label="?" className="round" name="Help" right>
            {(close) => <Help close={close} />}
          </Popover>
          <Popover
            right
            className="account-chip"
            name={`Account of ${me.name}`}
            label={<><span className="account-avatar" aria-hidden="true">{initials(me.name)}</span><span className="account-name">{me.name}</span><span className="account-role">{me.roles[0]}</span></>}
          >
            {() => (
              <div style={{ padding: 8, minWidth: 220 }}>
                <div className="strong">{me.name}</div>
                <div className="muted small">{me.email}</div>
                <div className="muted small" style={{ margin: "6px 0 10px" }}>{me.roles.join(", ")}</div>
                <button type="button" className="btn small block" onClick={leave}>Sign out</button>
              </div>
            )}
          </Popover>
          <img className="acl-logo" src="/acl-digital-logo-header.png" alt="ACL Digital" />
        </div>
      </div>
    </header>
  );
}

function Help({ close }: { close: () => void }) {
  const can = useCan();
  const tasks: [string, string, string][] = [
    ["Open and filter a dashboard", "/dashboards", "dashboards.view"],
    ["Ask for a report in your own words", "/reports", "reports.request"],
    ["See how a KPI is calculated", "/indicators", "glossary.view"],
    ["Find the meaning of a term", "/glossary", "glossary.view"],
    ["Change a target with an instruction", "/instructions", "instructions.use"],
    ["Get your exported files", "/downloads", "exports.create"],
  ];
  return (
    <div style={{ minWidth: 270 }}>
      {tasks.filter(([, , need]) => can(need)).map(([text, to]) => <Link key={to + text} className="item" to={to} onClick={close}>{text}</Link>)}
    </div>
  );
}

function Search() {
  const [text, setText] = useState("");
  const [wanted, setWanted] = useState("");
  const [index, setIndex] = useState(-1);
  const box = useRef<HTMLInputElement>(null);
  const go = useNavigate();
  useEffect(() => {
    const timer = setTimeout(() => setWanted(text.trim()), 220);
    return () => clearTimeout(timer);
  }, [text]);
  useEffect(() => {
    const jump = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        box.current?.focus();
      }
    };
    window.addEventListener("keydown", jump);
    return () => window.removeEventListener("keydown", jump);
  }, []);
  const found = useLoad<{ items: Hit[] }>(["search", wanted], `/search?q=${encodeURIComponent(wanted)}`, { enabled: wanted.length > 1 });
  const items = wanted.length > 1 ? found.data?.items ?? [] : [];
  const open = (hit: Hit | undefined) => {
    if (!hit) return;
    setText("");
    setWanted("");
    go(hit.link);
  };
  return (
    <div className="search" role="search">
      <Icon name="search" />
      <input
        ref={box}
        type="search" value={text} placeholder="Search dashboards, KPIs and terms" aria-label="Search dashboards, KPIs and terms"
        role="combobox" aria-expanded={wanted.length > 1} aria-controls="search-results" aria-activedescendant={index >= 0 ? `hit-${index}` : undefined}
        onChange={(e) => { setText(e.target.value); setIndex(-1); }}
        onBlur={() => setTimeout(() => setWanted(""), 150)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setIndex(Math.min(items.length - 1, index + 1)); }
          if (e.key === "ArrowUp") { e.preventDefault(); setIndex(Math.max(0, index - 1)); }
          if (e.key === "Enter") open(items[Math.max(0, index)]);
          if (e.key === "Escape") { setText(""); setWanted(""); }
        }}
      />
      <kbd className="kbd-hint">⌘K</kbd>
      {wanted.length > 1 && found.data && (
        <div className="pop" id="search-results" role="listbox" style={{ width: "100%" }}>
          {items.map((hit, i) => (
            <div key={hit.link + hit.name} id={`hit-${i}`} role="option" aria-selected={i === index} className="item" style={{ cursor: "pointer", background: i === index ? "var(--pale)" : undefined }} onMouseDown={() => open(hit)}>
              <span className="grow">{hit.name}</span><span className="muted small">{hit.type}</span>
            </div>
          ))}
          {!items.length && <p className="muted small" style={{ padding: 8 }}>Nothing found for “{wanted}”</p>}
        </div>
      )}
    </div>
  );
}

function Notices() {
  const notices = useLoad<{ items: Notice[] }>(["notifications"], "/notifications", { every: 45_000 });
  const client = useQueryClient();
  const me = useMe();
  const unread = notices.data?.items.filter((n) => !n.read_at).length ?? me.unread;
  const known = useRef<Set<string> | null>(null);
  const toast = useToast();
  useEffect(() => {
    if (!notices.data) return;
    const seen = known.current;
    if (seen) for (const n of notices.data.items) if (!seen.has(n.id) && !n.read_at) toast(n.title, n.link ? { link: ["Open", n.link] } : {});
    known.current = new Set(notices.data.items.map((n) => n.id));
  }, [notices.data, toast]);
  const read = async () => {
    await api.post("/notifications/read").catch(() => {});
    await client.invalidateQueries({ queryKey: ["notifications"] });
  };
  return (
    <Popover right className="round" name={`Notifications, ${unread} unread`} label={<><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"><path d="M6 9a6 6 0 0 1 12 0c0 6 2 7 2 7H4s2-1 2-7M10 20a2 2 0 0 0 4 0" /></svg>{unread > 0 && <span className="dot">{unread}</span>}</>}>
      {(close) => (
        <div style={{ width: 360 }}>
          <div className="row between" style={{ padding: "4px 8px" }}>
            <span className="strong">Notifications</span>
            {unread > 0 && <button type="button" className="link small" onClick={read}>Mark all as read</button>}
          </div>
          {notices.data?.items.slice(0, 20).map((n) => (
            <Link key={n.id} to={n.link || "/"} className="item" onClick={close} style={{ display: "block" }}>
              <span className={n.read_at ? "" : "strong"}>{n.title}</span>
              {n.body && <span className="muted small" style={{ display: "block" }}>{n.body}</span>}
              <span className="muted small">{when(n.created_at)}</span>
            </Link>
          ))}
          {!notices.data?.items.length && <p className="muted" style={{ padding: 8 }}>Nothing new</p>}
        </div>
      )}
    </Popover>
  );
}

/** Warns two minutes before the session ends for lack of activity. */
function IdleWarning({ minutes }: { minutes: number }) {
  const [left, setLeft] = useState(Infinity);
  useEffect(() => {
    const active = () => {
      // Reading and scrolling count as activity, so the server is told at most every five minutes.
      if (Date.now() - session.lastTouch > 300_000 && Date.now() - session.lastTouch < (minutes - 2) * 60_000) api.post("/me/active").catch(() => {});
    };
    const timer = setInterval(() => setLeft(Math.round((session.lastTouch + minutes * 60_000 - Date.now()) / 1000)), 5000);
    window.addEventListener("pointerdown", active);
    window.addEventListener("keydown", active);
    return () => {
      clearInterval(timer);
      window.removeEventListener("pointerdown", active);
      window.removeEventListener("keydown", active);
    };
  }, [minutes]);
  useEffect(() => {
    if (left <= 0) session.onSignedOut();
  }, [left]);
  if (left > 120) return null;
  const stay = async () => {
    await api.post("/me/active").catch(() => {});
    setLeft(Infinity);
  };
  return (
    <Dialog title="Are you still there?" onClose={stay} foot={<button type="button" className="btn main-action" onClick={stay}>Stay signed in</button>}>
      <p>You will be signed out in about {Math.max(1, Math.ceil(left / 60))} minutes because nothing has happened for a while.</p>
    </Dialog>
  );
}
