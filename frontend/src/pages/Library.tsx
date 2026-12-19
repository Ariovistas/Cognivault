import { useEffect, useRef, useState } from "react";
import { api, fmtBytes, fmtTime, type Doc, type Job } from "../api";
import type { Ctx } from "../App";
import SourceViewer from "../SourceViewer";
import { Badge, Card, Empty, ErrorNote, Progress, Spinner, Stat, statusTone, useLoad } from "../ui";

const ACCEPT = ".md,.markdown,.txt,.pdf,.docx,.html,.htm";

export default function LibraryPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const canEdit = ctx.ws.role !== "viewer";
  const docs = useLoad(() => api<Doc[]>(`/workspaces/${ws}/documents`), [ws]);
  const jobs = useLoad(() => api<Job[]>(`/workspaces/${ws}/jobs?limit=12`), [ws]);
  const [err, setErr] = useState<unknown>();
  const [drag, setDrag] = useState(false);
  const [shared, setShared] = useState(true);
  const [preview, setPreview] = useState<Doc | null>(null);
  const [filter, setFilter] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const pending = (jobs.data ?? []).some((j) => j.state === "QUEUED" || j.state === "RUNNING");

  // Poll while imports are running.
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(() => { jobs.reload(); docs.reload(); }, 1200);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending]);

  const upload = async (files: FileList | File[]) => {
    setErr(undefined);
    for (const f of Array.from(files)) {
      const form = new FormData();
      form.append("file", f);
      form.append("shared", String(shared));
      try {
        await api(`/workspaces/${ws}/documents`, { form, headers: { "Idempotency-Key": `${f.name}-${f.size}-${f.lastModified}` } });
      } catch (x) { setErr(x); }
    }
    jobs.reload(); docs.reload();
  };
  const act = async (path: string, method = "POST") => {
    try { await api(path, { method }); jobs.reload(); docs.reload(); } catch (x) { setErr(x); }
  };

  const list = (docs.data ?? []).filter((d) => d.name.toLowerCase().includes(filter.toLowerCase()));
  const totals = (docs.data ?? []).reduce((a, d) => ({ pages: a.pages + d.pages, chunks: a.chunks + d.chunks, bytes: a.bytes + d.bytes }), { pages: 0, chunks: 0, bytes: 0 });

  return (
    <div>
      <header className="page-head">
        <div><h1>Library</h1><p className="muted">{ctx.ws.name} · you are {ctx.ws.role === "owner" ? "an" : "an"} {ctx.ws.role}</p></div>
      </header>
      <div className="stats">
        <Stat label="documents" value={docs.data?.length ?? "–"} />
        <Stat label="pages and sections" value={totals.pages} />
        <Stat label="indexed passages" value={totals.chunks} />
        <Stat label="stored" value={fmtBytes(totals.bytes)} />
      </div>
      {canEdit && (
        <div className={`drop ${drag ? "over" : ""}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files); }}
          onClick={() => input.current?.click()} role="button" tabIndex={0}>
          <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={(e) => e.target.files && upload(e.target.files)} />
          <strong>Drop files here or click to choose</strong>
          <span className="muted">Markdown, text, PDF, Word (.docx) and HTML. Files stay on this machine.</span>
          <label className="check" onClick={(e) => e.stopPropagation()}>
            <input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} /> Share with everyone in this workspace
          </label>
        </div>
      )}
      <ErrorNote error={err ?? docs.error} />
      <div className="grid-2">
        <Card title="Documents" actions={<input className="search-small" placeholder="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} />}>
          {docs.loading && !docs.data ? <Spinner /> : list.length === 0 ? <Empty>No documents yet.{canEdit ? " Add some above." : ""}</Empty> : (
            <table className="table">
              <thead><tr><th>Name</th><th>Status</th><th className="num">Pages</th><th className="num">Passages</th><th className="num">Size</th><th /></tr></thead>
              <tbody>
                {list.map((d) => (
                  <tr key={d.id} className={preview?.id === d.id ? "sel" : ""}>
                    <td>
                      <button className="link" onClick={() => setPreview(d)} disabled={!d.revision_id}>{d.name}</button>
                      {!d.shared && <Badge tone="info">restricted</Badge>}
                      {d.revisions > 1 && <Badge>rev {d.revisions}</Badge>}
                      {d.error && <div className="small bad-text">{d.error}</div>}
                      {d.warnings?.length > 0 && <div className="small muted">{d.warnings.join(" ")}</div>}
                    </td>
                    <td><Badge tone={statusTone(d.status)}>{d.status}</Badge></td>
                    <td className="num">{d.pages}</td>
                    <td className="num">{d.chunks}</td>
                    <td className="num">{fmtBytes(d.bytes)}</td>
                    <td className="actions">
                      {canEdit && <button className="ghost small" onClick={() => act(`/workspaces/${ws}/documents/${d.id}/reindex`)}>Re-index</button>}
                      {canEdit && <button className="ghost small danger" onClick={() => confirm(`Delete ${d.name}? Answers that cited it will be hidden.`) && act(`/workspaces/${ws}/documents/${d.id}`, "DELETE")}>Delete</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </Card>
        <div className="stack">
          {preview && preview.revision_id ? (
            <Card className="viewer-card"><SourceViewer ws={ws} source={{ revision_id: preview.revision_id, page: 1, start: 0, end: 0, document: preview.name }} onClose={() => setPreview(null)} /></Card>
          ) : null}
          <Card title="Import jobs" actions={pending ? <Badge tone="warn">working</Badge> : null}>
            {(jobs.data ?? []).length === 0 ? <Empty>No imports yet.</Empty> : (
              <ul className="jobs">
                {jobs.data!.map((j) => (
                  <li key={j.id}>
                    <div className="row spread">
                      <span><b>{j.kind}</b> {j.document ?? `document ${j.document_id}`}</span>
                      <Badge tone={statusTone(j.state)}>{j.state.toLowerCase()}</Badge>
                    </div>
                    {(j.state === "RUNNING" || j.state === "QUEUED") && <Progress value={j.progress} />}
                    <div className="small muted">
                      {j.stage.toLowerCase()} · attempt {j.attempts}/{j.max_attempts} · {fmtTime(j.finished_at ?? j.created_at)}
                      {j.result && typeof j.result.seconds === "number" ? ` · ${j.result.seconds}s` : ""}
                    </div>
                    {j.error && <div className="small bad-text">{j.error}</div>}
                    {(j.state === "QUEUED" || j.state === "RUNNING") && canEdit && <button className="link small" onClick={() => act(`/workspaces/${ws}/jobs/${j.id}/cancel`)}>Cancel</button>}
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}
