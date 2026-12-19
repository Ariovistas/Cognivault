import { useEffect, useMemo, useState } from "react";
import { api, type GraphEdge, type GraphNode } from "../api";
import type { Ctx } from "../App";
import SourceViewer, { type SourceRef } from "../SourceViewer";
import { Badge, Card, Empty, ErrorNote, statusTone, useLoad } from "../ui";

interface View { focus: number | null; truncated: boolean; nodes: GraphNode[]; edges: GraphEdge[] }
interface Mention { document_id: number; document: string; revision_id: number; page: number; page_label: string; start: number; end: number; excerpt: string }
interface Neighbour { edge_id: number; node_id: number; label: string; relation: string; status: string; method: string; weight: number }
interface NodeDetail { id: number; label: string; kind: string; mention_count: number; mentions: Mention[]; neighbours: Neighbour[] }

const W = 760, H = 520;
const KIND_COLOR: Record<string, string> = { acronym: "#ffcc66", term: "#7cc4ff", concept: "#9be7a5", entity: "#f59ac0" };

/** Tiny force layout: repulsion, spring edges, centering. Deterministic start positions. */
function layout(nodes: GraphNode[], edges: GraphEdge[]) {
  const pos = new Map(nodes.map((n, i) => {
    const a = (i / Math.max(1, nodes.length)) * Math.PI * 2;
    const r = 140 + (i % 5) * 30;
    return [n.id, { x: W / 2 + Math.cos(a) * r, y: H / 2 + Math.sin(a) * r, vx: 0, vy: 0 }];
  }));
  for (let it = 0; it < 220; it++) {
    const ps = [...pos.values()];
    for (let i = 0; i < ps.length; i++) for (let j = i + 1; j < ps.length; j++) {
      const a = ps[i], b = ps[j];
      let dx = a.x - b.x, dy = a.y - b.y;
      const d2 = Math.max(dx * dx + dy * dy, 25);
      const f = 2600 / d2;
      dx *= f / Math.sqrt(d2); dy *= f / Math.sqrt(d2);
      a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
    }
    for (const e of edges) {
      const a = pos.get(e.src), b = pos.get(e.dst);
      if (!a || !b) continue;
      const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - 90) * 0.02;
      a.vx += (dx / d) * f; a.vy += (dy / d) * f; b.vx -= (dx / d) * f; b.vy -= (dy / d) * f;
    }
    for (const p of ps) {
      p.vx += (W / 2 - p.x) * 0.004; p.vy += (H / 2 - p.y) * 0.004;
      p.x = Math.min(W - 40, Math.max(40, p.x + p.vx * 0.5)); p.y = Math.min(H - 24, Math.max(24, p.y + p.vy * 0.5));
      p.vx *= 0.6; p.vy *= 0.6;
    }
  }
  return pos;
}

export default function GraphPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const [focus, setFocus] = useState("");
  const [applied, setApplied] = useState("");
  const [minWeight, setMinWeight] = useState(1);
  const view = useLoad(() => api<View>(`/workspaces/${ws}/graph?limit=60&min_weight=${minWeight}${applied ? `&focus=${encodeURIComponent(applied)}` : ""}`), [ws, applied, minWeight]);
  const [sel, setSel] = useState<number | null>(null);
  const node = useLoad(() => (sel ? api<NodeDetail>(`/workspaces/${ws}/graph/nodes/${sel}`) : Promise.resolve(undefined)), [ws, sel]);
  const [src, setSrc] = useState<SourceRef | null>(null);
  const [err, setErr] = useState<unknown>();
  useEffect(() => { setSel(null); setSrc(null); }, [ws, applied]);
  const pos = useMemo(() => (view.data ? layout(view.data.nodes, view.data.edges) : new Map()), [view.data]);
  const canReview = ctx.ws.role !== "viewer";
  const maxM = Math.max(1, ...(view.data?.nodes.map((n) => n.mentions) ?? [1]));

  const review = async (edge: number, status: string) => {
    try { await api(`/workspaces/${ws}/graph/edges/${edge}/review`, { body: { status } }); node.reload(); view.reload(); } catch (x) { setErr(x); }
  };

  return (
    <div>
      <header className="page-head"><div><h1>Knowledge graph</h1><p className="muted">Concepts found in your documents and how often they appear together. Every link keeps the passages behind it; editors can confirm or reject links.</p></div></header>
      <form className="ask-bar" onSubmit={(e) => { e.preventDefault(); setApplied(focus); }}>
        <input value={focus} onChange={(e) => setFocus(e.target.value)} placeholder="Focus on a concept, for example: stack, TCP, Raft" aria-label="Focus concept" />
        <label className="check">Min links <input type="number" min={1} max={20} value={minWeight} onChange={(e) => setMinWeight(Number(e.target.value))} style={{ width: 56 }} /></label>
        <button className="primary">Show</button>
        {applied && <button type="button" className="ghost" onClick={() => { setFocus(""); setApplied(""); }}>Clear</button>}
      </form>
      <ErrorNote error={err ?? view.error} />
      <div className="grid-2 graph-grid">
        <Card className="graph-card">
          {view.data && view.data.nodes.length === 0 ? <Empty>No concepts yet. Add documents to the library.</Empty> : (
            <svg viewBox={`0 0 ${W} ${H}`} className="graph" role="img" aria-label="Concept graph">
              {view.data?.edges.map((e) => {
                const a = pos.get(e.src), b = pos.get(e.dst);
                if (!a || !b) return null;
                return <line key={e.id} x1={a.x} y1={a.y} x2={b.x} y2={b.y} className={`edge ${e.status}`} strokeWidth={Math.min(6, 1 + e.weight)} />;
              })}
              {view.data?.nodes.map((n) => {
                const p = pos.get(n.id);
                if (!p) return null;
                const r = 6 + 10 * Math.sqrt(n.mentions / maxM);
                return (
                  <g key={n.id} className={`node ${sel === n.id ? "sel" : ""} ${view.data!.focus === n.id ? "focus" : ""}`} transform={`translate(${p.x},${p.y})`} onClick={() => setSel(n.id)}>
                    <circle r={r} fill={KIND_COLOR[n.kind] ?? "#ccc"} />
                    <text y={-r - 4} textAnchor="middle">{n.label.length > 18 ? `${n.label.slice(0, 17)}…` : n.label}<title>{n.label}</title></text>
                  </g>
                );
              })}
            </svg>
          )}
          <div className="legend">{Object.entries(KIND_COLOR).map(([k, c]) => <span key={k}><i style={{ background: c }} />{k}</span>)}<span><i className="dash" />candidate link</span><span><i className="solid" />confirmed</span>
            {view.data?.truncated && <span className="muted">showing the 60 most mentioned</span>}</div>
        </Card>
        <div className="stack">
          {!node.data ? <Card><Empty>Click a concept to see where it appears.</Empty></Card> : (
            <Card title={node.data.label} actions={<Badge>{node.data.kind}</Badge>}>
              <p className="muted small">{node.data.mention_count} mentions</p>
              <h3>Linked concepts</h3>
              <ul className="neigh">
                {node.data.neighbours.slice(0, 12).map((nb) => (
                  <li key={nb.edge_id}>
                    <button className="link" onClick={() => setSel(nb.node_id)}>{nb.label}</button>
                    <span className="muted small"> {nb.relation} ×{nb.weight}</span> <Badge tone={statusTone(nb.status)}>{nb.status}</Badge>
                    {canReview && nb.status !== "confirmed" && <button className="ghost small" onClick={() => review(nb.edge_id, "confirmed")}>Confirm</button>}
                    {canReview && nb.status !== "rejected" && <button className="ghost small" onClick={() => review(nb.edge_id, "rejected")}>Reject</button>}
                  </li>
                ))}
              </ul>
              <h3>Mentions</h3>
              <ul className="mentions">
                {node.data.mentions.slice(0, 8).map((m, i) => (
                  <li key={i}><button className="link" onClick={() => setSrc({ revision_id: m.revision_id, page: m.page, start: m.start, end: m.end, document: m.document, label: m.page_label })}>{m.document} · {m.page_label}</button><p className="small muted">{m.excerpt}</p></li>
                ))}
              </ul>
            </Card>
          )}
          {src && <Card className="viewer-card"><SourceViewer ws={ws} source={src} onClose={() => setSrc(null)} /></Card>}
        </div>
      </div>
    </div>
  );
}
