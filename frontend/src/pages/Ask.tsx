import { type FormEvent, useEffect, useRef, useState } from "react";
import { api, type Answer, type Evidence } from "../api";
import type { Ctx } from "../App";
import SourceViewer, { type SourceRef } from "../SourceViewer";
import { Badge, Card, ErrorNote, Spinner, statusTone, useLoad } from "../ui";

interface Conversation { id: number; title: string; updated_at: string; turns?: StoredTurn[] }
interface Turn extends Answer { id: number; feedback?: number | null; hidden?: string | null }
interface StoredTurn { id: number; question: string | null; status: Answer["status"]; feedback: number | null; hidden: string | null; result?: Answer }

const SUGGESTIONS = ["What is a stack?", "How much is the final exam worth?", "How does TCP differ from UDP?", "What does the Raft paper say about leader election?"];

export default function AskPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const convs = useLoad(() => api<Conversation[]>(`/workspaces/${ws}/conversations`), [ws]);
  const [cid, setCid] = useState<number | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>();
  const [source, setSource] = useState<SourceRef | null>(null);
  const [opts, setOpts] = useState({ mode: "hybrid", graph: false });
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => { setCid(null); setTurns([]); setSource(null); }, [ws]);
  useEffect(() => end.current?.scrollIntoView({ behavior: "smooth" }), [turns.length, busy]);

  const open = async (id: number) => {
    const c = await api<Conversation>(`/workspaces/${ws}/conversations/${id}`);
    setCid(id);
    setTurns((c.turns ?? []).map((t) => ({
      question: t.question ?? "(removed)", answer: "", claims: [], evidence: [], generator: "", reason: t.hidden,
      trace: { coverage: 0, missing_terms: [], mode: "", retrieval_query: "" },
      ...(t.result ?? {}), status: t.hidden ? "abstained" : t.status, id: t.id, feedback: t.feedback, hidden: t.hidden,
    })));
    setSource(null);
  };

  const ask = async (question: string) => {
    if (!question.trim()) return;
    setBusy(true); setErr(undefined);
    try {
      let id = cid;
      if (id === null) {
        const c = await api<Conversation>(`/workspaces/${ws}/conversations`, { body: { title: question.slice(0, 80) } });
        id = c.id; setCid(id); convs.reload();
      }
      const t = await api<Turn>(`/workspaces/${ws}/conversations/${id}/turns`, { body: { question, mode: opts.mode, graph: opts.graph } });
      setTurns((ts) => [...ts, { ...t, id: t.turn_id ?? ts.length }]);
      setQ("");
      const claim = t.claims.find((c) => c.citations.length > 0);
      const first = claim && t.evidence.find((e) => e.id === claim.citations[0]);
      if (claim && first) setSource(toRef(first, claim.text));
    } catch (x) { setErr(x); } finally { setBusy(false); }
  };

  const submit = (e: FormEvent) => { e.preventDefault(); ask(q); };
  const rate = async (t: Turn, value: number) => {
    await api(`/workspaces/${ws}/turns/${t.id}/feedback`, { body: { value } });
    setTurns((ts) => ts.map((x) => (x.id === t.id ? { ...x, feedback: value } : x)));
  };

  return (
    <div className={`ask-layout ${source ? "with-source" : ""}`}>
      <aside className="conv-list card">
        <button className="primary block" onClick={() => { setCid(null); setTurns([]); setSource(null); }}>New conversation</button>
        {convs.data?.length === 0 && <p className="muted small">Your conversations are private to you.</p>}
        {convs.data?.map((c) => (
          <button key={c.id} className={`conv ${c.id === cid ? "on" : ""}`} onClick={() => open(c.id)}>{c.title || "Untitled"}</button>
        ))}
      </aside>
      <section className="chat">
        <header className="page-head">
          <div><h1>Ask your library</h1><p className="muted">Every sentence cites the passage it came from. If the documents don't cover it, Cognivault says so.</p></div>
        </header>
        {turns.length === 0 && !busy && (
          <Card>
            <p className="muted">Try one of these:</p>
            <div className="chips">{SUGGESTIONS.map((s) => <button key={s} className="chip" onClick={() => ask(s)}>{s}</button>)}</div>
          </Card>
        )}
        {turns.map((t) => <TurnView key={t.id} t={t} onCite={(e, q) => setSource(toRef(e, q))} onRate={(v) => rate(t, v)} active={source} />)}
        {busy && <div className="turn"><div className="q">{q}</div><div className="a"><Spinner /> Searching and checking evidence…</div></div>}
        <div ref={end} />
        <ErrorNote error={err} />
        <form className="ask-bar" onSubmit={submit}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about your documents…" maxLength={2000} aria-label="Question" />
          <select value={opts.mode} onChange={(e) => setOpts({ ...opts, mode: e.target.value })} aria-label="Retrieval mode">
            <option value="hybrid">Hybrid</option><option value="lexical">Keyword</option><option value="dense">Semantic</option>
          </select>
          <label className="check"><input type="checkbox" checked={opts.graph} onChange={(e) => setOpts({ ...opts, graph: e.target.checked })} />Graph</label>
          <button className="primary" disabled={busy || !q.trim()}>Ask</button>
        </form>
      </section>
      {source && <aside className="source-pane card"><SourceViewer ws={ws} source={source} onClose={() => setSource(null)} /></aside>}
    </div>
  );
}

const toRef = (e: Evidence, quote?: string): SourceRef => ({ revision_id: e.revision_id, page: e.page, start: e.start, end: e.end, document: e.document, label: e.page_label, quote });

function TurnView({ t, onCite, onRate, active }: { t: Turn; onCite: (e: Evidence, quote?: string) => void; onRate: (v: number) => void; active: SourceRef | null }) {
  const byId = Object.fromEntries(t.evidence.map((e) => [e.id, e]));
  const [showAll, setShowAll] = useState(false);
  const cited = t.evidence.filter((e) => t.claims.some((c) => c.citations.includes(e.id)));
  return (
    <div className="turn">
      <div className="q">{t.question}</div>
      <div className="a">
        <div className="row spread">
          <Badge tone={statusTone(t.status)}>{t.status === "conflict" ? "sources disagree" : t.status}</Badge>
          <span className="muted small">{t.generator} · coverage {Math.round((t.trace?.coverage ?? 0) * 100)}%</span>
        </div>
        {t.status === "abstained" ? <p className="abstain">{t.reason}</p> : (
          <>
            {t.status === "conflict" && <p className="note warn">These documents give different answers. Check which one is current.</p>}
            <ul className="claims">
              {t.claims.map((c, i) => (
                <li key={i}>
                  {c.text}{" "}
                  {c.citations.map((id) => byId[id] && (
                    <button key={id} className={`cite ${active && active.revision_id === byId[id].revision_id && active.start === byId[id].start ? "on" : ""}`}
                      onClick={() => onCite(byId[id], c.text)} title={`${byId[id].document}, ${byId[id].page_label}`}>{id}</button>
                  ))}
                </li>
              ))}
            </ul>
          </>
        )}
        <div className="sources">
          {(showAll ? t.evidence : cited).map((e) => (
            <button key={e.id} className="src" onClick={() => onCite(e)}>
              <b>{e.id}</b> {e.document} <span className="muted">· {e.page_label}</span>
            </button>
          ))}
          {t.evidence.length > cited.length && <button className="link small" onClick={() => setShowAll(!showAll)}>{showAll ? "Only cited" : `All ${t.evidence.length} passages read`}</button>}
        </div>
        {t.trace?.missing_terms?.length > 0 && t.status === "conflict" && <p className="muted small">Not found in your documents: {t.trace.missing_terms.join(", ")}</p>}
        {t.id > 0 && (
          <div className="row feedback">
            <span className="muted small">Was this useful?</span>
            <button className={`ghost ${t.feedback === 1 ? "on" : ""}`} onClick={() => onRate(1)} aria-label="Helpful">▲</button>
            <button className={`ghost ${t.feedback === -1 ? "on" : ""}`} onClick={() => onRate(-1)} aria-label="Not helpful">▼</button>
          </div>
        )}
      </div>
    </div>
  );
}
