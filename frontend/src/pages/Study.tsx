import { useState } from "react";
import { api, type StudyItem, type StudySet } from "../api";
import type { Ctx } from "../App";
import SourceViewer, { type SourceRef } from "../SourceViewer";
import { Badge, Card, Empty, ErrorNote, Stat, statusTone, useLoad } from "../ui";

interface Stats { attempts: number; correct: number; accuracy: number | null; due_today: number }

export default function StudyPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const sets = useLoad(() => api<StudySet[]>(`/workspaces/${ws}/study/sets`), [ws]);
  const stats = useLoad(() => api<Stats>(`/workspaces/${ws}/study/stats`), [ws]);
  const due = useLoad(() => api<StudyItem[]>(`/workspaces/${ws}/study/due`), [ws]);
  const [open, setOpen] = useState<number | null>(null);
  const [mode, setMode] = useState<"review" | "edit">("review");
  const [err, setErr] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ name: "Week 1 revision", cards: 8, quizzes: 4 });

  const generate = async () => {
    setBusy(true); setErr(undefined);
    try {
      const s = await api<{ id: number }>(`/workspaces/${ws}/study/sets`, { body: form });
      sets.reload(); setOpen(s.id); setMode("edit");
    } catch (x) { setErr(x); } finally { setBusy(false); }
  };
  const reloadAll = () => { sets.reload(); stats.reload(); due.reload(); };

  return (
    <div>
      <header className="page-head"><div><h1>Study</h1><p className="muted">Cards and quizzes drafted from your documents. Every item links to its source. Reviews follow a 1, 3, 7, 14 day schedule.</p></div></header>
      <div className="stats">
        <Stat label="due today" value={stats.data?.due_today ?? "–"} />
        <Stat label="reviews" value={stats.data?.attempts ?? "–"} />
        <Stat label="accuracy" value={stats.data?.accuracy == null ? "–" : `${Math.round(stats.data.accuracy * 100)}%`} />
        <Stat label="study sets" value={sets.data?.length ?? "–"} />
      </div>
      <ErrorNote error={err} />
      <div className="grid-2">
        <div className="stack">
          <Card title="Review now" actions={<Badge tone={due.data?.length ? "warn" : "good"}>{due.data?.length ?? 0} due</Badge>}>
            {due.data && due.data.length > 0 ? <Reviewer ws={ws} items={due.data} onDone={reloadAll} /> : <Empty>Nothing due. Accept items in a set to add them to your schedule.</Empty>}
          </Card>
          <Card title="Make a study set">
            <div className="form-row">
              <label>Name<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></label>
              <label>Cards<input type="number" min={0} max={100} value={form.cards} onChange={(e) => setForm({ ...form, cards: Number(e.target.value) })} /></label>
              <label>Quizzes<input type="number" min={0} max={50} value={form.quizzes} onChange={(e) => setForm({ ...form, quizzes: Number(e.target.value) })} /></label>
              <button className="primary" onClick={generate} disabled={busy}>{busy ? "Drafting…" : "Draft from library"}</button>
            </div>
            <p className="muted small">Drafts are built from definitions in your documents. Nothing is scheduled until you accept it.</p>
          </Card>
        </div>
        <Card title="Your study sets">
          {(sets.data ?? []).length === 0 ? <Empty>No sets yet.</Empty> : (
            <ul className="sets">
              {sets.data!.map((s) => (
                <li key={s.id}>
                  <button className="link" onClick={() => { setOpen(open === s.id ? null : s.id); setMode("edit"); }}>{s.name}</button>
                  <span className="muted small"> {s.accepted}/{s.items} accepted</span>
                  {open === s.id && mode === "edit" && <SetEditor ws={ws} id={s.id} onChange={reloadAll} />}
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}

function Reviewer({ ws, items, onDone }: { ws: number; items: StudyItem[]; onDone: () => void }) {
  const [i, setI] = useState(0);
  const [flip, setFlip] = useState(false);
  const [choice, setChoice] = useState<number | null>(null);
  const [src, setSrc] = useState<SourceRef | null>(null);
  const item = items[i];
  if (!item) return <Empty>Done for today.</Empty>;
  const next = async (correct: boolean | null, ch: number | null = null) => {
    await api(`/workspaces/${ws}/study/items/${item.id}/attempts`, { body: ch === null ? { correct } : { choice: ch } });
    setFlip(false); setChoice(null); setSrc(null);
    if (i + 1 >= items.length) onDone(); else setI(i + 1);
  };
  const c = item.content;
  return (
    <div className="review">
      <div className="small muted">{i + 1} of {items.length} · {item.kind}</div>
      {item.kind === "card" ? (
        <>
          <div className={`flash ${flip ? "back" : ""}`} onClick={() => setFlip(!flip)} role="button" tabIndex={0}>
            {flip ? c.back : c.front}
            {!flip && <small>Click to show the answer</small>}
          </div>
          {flip && <div className="row"><button onClick={() => next(false)}>Again</button><button className="primary" onClick={() => next(true)}>Got it</button></div>}
        </>
      ) : (
        <>
          <p className="quiz-q">{c.question}</p>
          <ol className="choices">
            {c.choices?.map((ch, k) => (
              <li key={k}><button disabled={choice !== null} className={choice === null ? "" : k === c.answer ? "right" : k === choice ? "wrong" : ""} onClick={() => setChoice(k)}>{ch}</button></li>
            ))}
          </ol>
          {choice !== null && <div className="row spread"><span className="small">{choice === c.answer ? "Correct." : "Not quite."} {c.explanation}</span><button className="primary" onClick={() => next(null, choice)}>Next</button></div>}
        </>
      )}
      <button className="link small" onClick={() => setSrc(src ? null : { revision_id: item.source.revision_id, page: item.source.page, start: item.source.start, end: item.source.end, document: "Source" })}>{src ? "Hide source" : "Show source"}</button>
      {src && <SourceViewer ws={ws} source={src} />}
    </div>
  );
}

function SetEditor({ ws, id, onChange }: { ws: number; id: number; onChange: () => void }) {
  const set = useLoad(() => api<{ items: StudyItem[] }>(`/workspaces/${ws}/study/sets/${id}`), [ws, id]);
  const patch = async (item: StudyItem, status: StudyItem["status"]) => {
    await api(`/workspaces/${ws}/study/items/${item.id}`, { method: "PATCH", body: { status } });
    set.reload(); onChange();
  };
  const acceptAll = async () => {
    for (const it of set.data?.items ?? []) if (it.status === "draft") await api(`/workspaces/${ws}/study/items/${it.id}`, { method: "PATCH", body: { status: "accepted" } });
    set.reload(); onChange();
  };
  return (
    <div className="set-editor">
      <div className="row"><button className="small" onClick={acceptAll}>Accept all drafts</button></div>
      {set.data?.items.map((it) => (
        <div key={it.id} className="item">
          <div className="row spread"><Badge tone={statusTone(it.status)}>{it.status}</Badge><span className="small muted">{it.kind}</span></div>
          <p><b>{it.content.front ?? it.content.question}</b></p>
          <p className="small">{it.content.back ?? it.content.choices?.[it.content.answer ?? 0]}</p>
          <p className="small muted">“{it.source.excerpt.slice(0, 140)}”</p>
          <div className="row">
            <button className="small" disabled={it.status === "accepted"} onClick={() => patch(it, "accepted")}>Accept</button>
            <button className="small ghost" disabled={it.status === "rejected"} onClick={() => patch(it, "rejected")}>Reject</button>
          </div>
        </div>
      ))}
    </div>
  );
}
