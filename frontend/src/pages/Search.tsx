import { type FormEvent, useState } from "react";
import { api, type Hit, type SearchResult } from "../api";
import type { Ctx } from "../App";
import SourceViewer, { type SourceRef } from "../SourceViewer";
import { Badge, Card, Empty, ErrorNote, Spinner } from "../ui";

const LANES: Record<string, string> = { lexical: "keyword", dense: "semantic", graph: "graph" };

export default function SearchPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [rerank, setRerank] = useState(true);
  const [graph, setGraph] = useState(false);
  const [res, setRes] = useState<SearchResult>();
  const [err, setErr] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [src, setSrc] = useState<SourceRef | null>(null);

  const run = async (e?: FormEvent) => {
    e?.preventDefault();
    if (!q.trim()) return;
    setBusy(true); setErr(undefined);
    try {
      setRes(await api<SearchResult>(`/workspaces/${ws}/search`, { body: { query: q, mode, rerank, graph, k: 10, explain: true } }));
    } catch (x) { setErr(x); } finally { setBusy(false); }
  };
  const open = (h: Hit) => setSrc({ revision_id: h.revision_id, page: h.page, start: h.start, end: h.end, document: h.document, label: h.page_label });

  return (
    <div>
      <header className="page-head"><div><h1>Search</h1><p className="muted">Keyword and semantic search, fused with reciprocal rank fusion and re-ranked. Each result shows which lane found it.</p></div></header>
      <form className="ask-bar" onSubmit={run}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search passages…" aria-label="Search query" />
        <div className="seg">
          {["hybrid", "lexical", "dense"].map((m) => <button type="button" key={m} className={mode === m ? "on" : ""} onClick={() => setMode(m)}>{m === "lexical" ? "keyword" : m === "dense" ? "semantic" : m}</button>)}
        </div>
        <label className="check"><input type="checkbox" checked={rerank} onChange={(e) => setRerank(e.target.checked)} />Re-rank</label>
        <label className="check"><input type="checkbox" checked={graph} onChange={(e) => setGraph(e.target.checked)} />Graph</label>
        <button className="primary" disabled={busy}>Search</button>
      </form>
      <ErrorNote error={err} />
      {res?.degraded && <div className="note warn">{res.degraded}</div>}
      <div className={`grid-2 ${src ? "" : "single"}`}>
        <div>
          {busy && <Spinner />}
          {res && (
            <p className="muted small">{res.results.length} results from {res.searched_documents} documents in {res.timings.total_ms?.toFixed(1)} ms
              {Object.entries(res.timings).filter(([k]) => k !== "total_ms").map(([k, v]) => ` · ${k.replace("_ms", "")} ${v.toFixed(1)}`).join("")}</p>
          )}
          {res && res.results.length === 0 && <Empty>Nothing matched. Try other words or the semantic mode.</Empty>}
          {res?.results.map((h, i) => (
            <Card key={h.chunk_id} className={`hit ${src?.start === h.start && src.revision_id === h.revision_id ? "sel" : ""}`}>
              <div className="row spread">
                <button className="link" onClick={() => open(h)}><b>{i + 1}.</b> {h.document} <span className="muted">· {h.page_label}</span></button>
                <span className="score">{h.score.toFixed(3)}</span>
              </div>
              <p className="excerpt">{h.text.length > 360 ? h.text.slice(0, 360) + "…" : h.text}</p>
              <div className="row">
                {Object.entries(h.lanes ?? {}).map(([lane, rank]) => <Badge key={lane} tone="info">{LANES[lane] ?? lane} #{rank}</Badge>)}
                {h.rerank && <Badge>rerank {h.rerank.score.toFixed(2)}</Badge>}
              </div>
            </Card>
          ))}
        </div>
        {src && <Card className="viewer-card sticky"><SourceViewer ws={ws} source={src} onClose={() => setSrc(null)} /></Card>}
      </div>
    </div>
  );
}
