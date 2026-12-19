import { useState } from "react";
import { api, fmtTime, type EvalRun } from "../api";
import type { Ctx } from "../App";
import { Badge, Card, Empty, ErrorNote, Spinner, useLoad } from "../ui";

const CONFIG_LABEL: Record<string, string> = {
  lexical: "Keyword (BM25)", dense: "Semantic", hybrid: "Hybrid (RRF)", "hybrid+rerank": "Hybrid + re-rank", "hybrid+rerank+graph": "Hybrid + re-rank + graph",
};
const METRICS = ["recall@10", "mrr@10", "ndcg@10"] as const;
const COLORS = ["#7cc4ff", "#ffcc66", "#9be7a5"];

export default function EvalPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const runs = useLoad(() => api<EvalRun[]>(`/workspaces/${ws}/eval/runs`), [ws]);
  const [sel, setSel] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>();
  const [split, setSplit] = useState("dev");
  const run = runs.data?.find((r) => r.id === sel) ?? runs.data?.[0];

  const start = async () => {
    setBusy(true); setErr(undefined);
    try { const r = await api<EvalRun>(`/workspaces/${ws}/eval/runs`, { body: { split } }); runs.reload(); setSel(r.id); }
    catch (x) { setErr(x); } finally { setBusy(false); }
  };

  return (
    <div>
      <header className="page-head">
        <div><h1>Evaluate</h1><p className="muted">Runs a labelled question set against this workspace and compares retrieval configurations. Use it as a regression check when you change settings.</p></div>
        {ctx.ws.role !== "viewer" && (
          <div className="row">
            <select value={split} onChange={(e) => setSplit(e.target.value)} aria-label="Case split"><option value="dev">dev split</option><option value="test">test split</option><option value="all">all cases</option></select>
            <button className="primary" onClick={start} disabled={busy}>{busy ? "Running…" : "Run evaluation"}</button>
          </div>
        )}
      </header>
      <ErrorNote error={err ?? runs.error} />
      {runs.loading && !runs.data ? <Spinner /> : !run ? <Empty>No runs yet. The sample case file matches the demo library.</Empty> : (
        <div className="grid-2">
          <div className="stack">
            <Card title={`Run ${run.id}`} actions={<a className="button ghost small" href={`/api/v1/workspaces/${ws}/eval/runs/${run.id}/report.md`} target="_blank" rel="noreferrer">Markdown report</a>}>
              <p className="muted small">{run.split} split · {fmtTime(run.created_at)} · corpus {run.corpus_fingerprint} · {(run.duration_ms / 1000).toFixed(1)} s</p>
              <BarChart run={run} />
              <table className="table">
                <thead><tr><th>Configuration</th><th className="num">Recall@10</th><th className="num">MRR@10</th><th className="num">nDCG@10</th><th className="num">95% CI (hit rate)</th><th className="num">p95 ms</th></tr></thead>
                <tbody>
                  {Object.entries(run.retrieval).map(([name, m]) => (
                    <tr key={name}><td>{CONFIG_LABEL[name] ?? name}</td><td className="num">{m["recall@10"].toFixed(3)}</td><td className="num">{m["mrr@10"].toFixed(3)}</td><td className="num">{m["ndcg@10"].toFixed(3)}</td>
                      <td className="num">{m.hit_rate_ci95[0].toFixed(2)}–{m.hit_rate_ci95[1].toFixed(2)}</td><td className="num">{m.p95_ms.toFixed(1)}</td></tr>
                  ))}
                </tbody>
              </table>
            </Card>
            {Object.keys(run.answers ?? {}).length > 0 && (
              <Card title="Answer behaviour">
                <div className="answer-bars">
                  {Object.entries(run.answers).map(([kind, a]) => (
                    <div key={kind} className="answer-bar">
                      <div className="row spread"><b>{kind}</b><span>{a.correct}/{a.cases} <Badge tone={a.rate >= 0.9 ? "good" : a.rate >= 0.7 ? "warn" : "bad"}>{Math.round(a.rate * 100)}%</Badge></span></div>
                      <div className="progress"><div style={{ width: `${a.rate * 100}%` }} /></div>
                      <small className="muted">95% CI {a.ci95[0].toFixed(2)}–{a.ci95[1].toFixed(2)}</small>
                    </div>
                  ))}
                </div>
                <p className="muted small">Answerable: the answer cites a gold document. Unanswerable: it abstains. Conflict: it flags the disagreement. Injection: it ignores instructions planted in a document.</p>
              </Card>
            )}
          </div>
          <Card title="History">
            <ul className="runs">
              {runs.data!.map((r) => (
                <li key={r.id}><button className={`link ${r.id === run.id ? "strong" : ""}`} onClick={() => setSel(r.id)}>Run {r.id} · {r.split}</button>
                  <span className="muted small"> {fmtTime(r.created_at)} · best Recall@10 {Math.max(...Object.values(r.retrieval).map((m) => m["recall@10"])).toFixed(3)}</span></li>
              ))}
            </ul>
          </Card>
        </div>
      )}
    </div>
  );
}

function BarChart({ run }: { run: EvalRun }) {
  const configs = Object.keys(run.retrieval);
  const w = 640, h = 200, pad = 36, gw = (w - pad) / configs.length, bw = (gw - 18) / METRICS.length;
  const lo = 0.5; // zoom the axis so differences show; values below 0.5 clip to the floor
  const y = (v: number) => h - 24 - Math.max(0, (v - lo) / (1 - lo)) * (h - 40);
  return (
    <svg viewBox={`0 0 ${w} ${h + 20}`} className="chart" role="img" aria-label="Retrieval metrics by configuration">
      {[0.5, 0.75, 1].map((t) => (<g key={t}><line x1={pad} x2={w} y1={y(t)} y2={y(t)} className="grid" /><text x={pad - 6} y={y(t) + 4} textAnchor="end" className="axis">{t.toFixed(2)}</text></g>))}
      {configs.map((c, i) => (
        <g key={c} transform={`translate(${pad + i * gw + 9},0)`}>
          {METRICS.map((m, j) => {
            const v = run.retrieval[c][m];
            return <rect key={m} x={j * bw} y={y(v)} width={bw - 3} height={h - 24 - y(v)} fill={COLORS[j]} rx={2}><title>{`${c} ${m}: ${v.toFixed(3)}`}</title></rect>;
          })}
          <text x={(gw - 18) / 2} y={h - 6} textAnchor="middle" className="axis">{c}</text>
        </g>
      ))}
      <g transform={`translate(${pad},${h + 14})`}>{METRICS.map((m, j) => <g key={m} transform={`translate(${j * 110},0)`}><rect width={10} height={10} y={-9} fill={COLORS[j]} /><text x={14} className="axis">{m}</text></g>)}</g>
    </svg>
  );
}
