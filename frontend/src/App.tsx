import { useCallback, useEffect, useState } from "react";
import { api, ApiError, setCsrf, type Session, type Workspace } from "./api";
import { Spinner } from "./ui";
import AuthPage from "./pages/Auth";
import LibraryPage from "./pages/Library";
import AskPage from "./pages/Ask";
import SearchPage from "./pages/Search";
import StudyPage from "./pages/Study";
import GraphPage from "./pages/Graph";
import EvalPage from "./pages/Evaluate";
import AdminPage from "./pages/Admin";

const PAGES = [
  { path: "/ask", label: "Ask", icon: "◎", hint: "Cited answers" },
  { path: "/library", label: "Library", icon: "▤", hint: "Documents and imports" },
  { path: "/search", label: "Search", icon: "⌕", hint: "Hybrid retrieval" },
  { path: "/study", label: "Study", icon: "✎", hint: "Cards and quizzes" },
  { path: "/graph", label: "Graph", icon: "⋈", hint: "Concepts and links" },
  { path: "/evaluate", label: "Evaluate", icon: "▲", hint: "Retrieval quality" },
  { path: "/admin", label: "Admin", icon: "⚙", hint: "People and backups" },
] as const;

export interface Ctx {
  session: Session;
  ws: Workspace;
  go: (path: string) => void;
  refreshSession: () => Promise<void>;
}

function currentPath() {
  const p = window.location.pathname;
  return PAGES.some((x) => p.startsWith(x.path)) ? p : "/ask";
}

export default function App() {
  const [session, setSession] = useState<Session | null>();
  const [needsSetup, setNeedsSetup] = useState(false);
  const [path, setPath] = useState(currentPath());
  const [wsId, setWsId] = useState<number | null>(() => Number(localStorage.getItem("cv-ws")) || null);

  const refreshSession = useCallback(async () => {
    try {
      const s = await api<Session>("/session");
      setCsrf(s.csrf_token);
      setSession(s);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        const st = await api<{ needs_setup: boolean }>("/setup").catch(() => ({ needs_setup: false }));
        setNeedsSetup(st.needs_setup);
        setSession(null);
      } else setSession(null);
    }
  }, []);

  useEffect(() => {
    refreshSession();
    const onPop = () => setPath(currentPath());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [refreshSession]);

  const go = (p: string) => {
    window.history.pushState(null, "", p);
    setPath(p);
    window.scrollTo(0, 0);
  };

  if (session === undefined) return <div className="center"><Spinner /></div>;
  if (session === null)
    return <AuthPage needsSetup={needsSetup} onSignedIn={(s) => (setCsrf(s.csrf_token), setSession(s), setNeedsSetup(false))} />;

  const ws = session.workspaces.find((w) => w.id === wsId) ?? session.workspaces[0];
  const ctx: Ctx | null = ws ? { session, ws, go, refreshSession } : null;
  const signOut = async () => {
    await api("/session", { method: "DELETE" }).catch(() => undefined);
    setSession(null);
  };
  const pick = (id: number) => {
    localStorage.setItem("cv-ws", String(id));
    setWsId(id);
  };
  const visible = PAGES.filter((p) => p.path !== "/admin" || session.user.is_admin || ws?.role === "owner");

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand" onClick={() => go("/ask")}>
          <img src="/favicon.svg" alt="" />
          <div>
            <strong>Cognivault</strong>
            <small>private knowledge workspace</small>
          </div>
        </div>
        <label className="ws-pick">
          <span>Workspace</span>
          <select value={ws?.id ?? ""} onChange={(e) => pick(Number(e.target.value))}>
            {session.workspaces.map((w) => (
              <option key={w.id} value={w.id}>{w.name} ({w.role})</option>
            ))}
          </select>
        </label>
        <nav>
          {visible.map((p) => (
            <a key={p.path} href={p.path} className={path.startsWith(p.path) ? "on" : ""}
              onClick={(e) => { e.preventDefault(); go(p.path); }}>
              <span className="icon">{p.icon}</span>
              <span>{p.label}<small>{p.hint}</small></span>
            </a>
          ))}
        </nav>
        <div className="me">
          <div><strong>{session.user.display_name || session.user.username}</strong><small>{session.user.username}{session.user.is_admin ? " · admin" : ""}</small></div>
          <button className="ghost" onClick={signOut}>Sign out</button>
        </div>
        <small className="ver">v{session.version} · runs on your machine</small>
      </aside>
      <main className="main">
        {!ctx ? (
          <div className="card"><h2>No workspace yet</h2><p>Ask an owner to add you to a workspace, or create one in Admin.</p></div>
        ) : path.startsWith("/library") ? <LibraryPage ctx={ctx} />
          : path.startsWith("/search") ? <SearchPage ctx={ctx} />
          : path.startsWith("/study") ? <StudyPage ctx={ctx} />
          : path.startsWith("/graph") ? <GraphPage ctx={ctx} />
          : path.startsWith("/evaluate") ? <EvalPage ctx={ctx} />
          : path.startsWith("/admin") ? <AdminPage ctx={ctx} />
          : <AskPage ctx={ctx} />}
      </main>
    </div>
  );
}
