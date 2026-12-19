import { useState } from "react";
import { api, fmtBytes, fmtTime, type User } from "../api";
import type { Ctx } from "../App";
import { Badge, Card, Empty, ErrorNote, statusTone, useLoad } from "../ui";

interface Member { user_id: number; username: string; display_name: string; role: string }
interface Backup { name: string; created_at: string; bytes: number; counts?: Record<string, number> }
interface Check { check: string; ok: boolean; level: string; detail: string; fix: string | null }
interface Doctor { status: string; checks: Check[]; counts?: Record<string, number> }

export default function AdminPage({ ctx }: { ctx: Ctx }) {
  const ws = ctx.ws.id;
  const isAdmin = ctx.session.user.is_admin;
  const isOwner = ctx.ws.role === "owner";
  const members = useLoad(() => api<Member[]>(`/workspaces/${ws}/members`), [ws]);
  const users = useLoad(() => (isAdmin ? api<User[]>("/users") : Promise.resolve([] as User[])), [isAdmin]);
  const backups = useLoad(() => (isAdmin ? api<Backup[]>("/admin/backups") : Promise.resolve([] as Backup[])), [isAdmin]);
  const doctor = useLoad(() => (isAdmin ? api<Doctor>("/admin/doctor") : Promise.resolve(undefined)), [isAdmin]);
  const [err, setErr] = useState<unknown>();
  const [note, setNote] = useState("");
  const [nu, setNu] = useState({ username: "", password: "", display_name: "" });
  const [nw, setNw] = useState("");

  const call = async (fn: () => Promise<unknown>, done?: string) => {
    setErr(undefined); setNote("");
    try { await fn(); if (done) setNote(done); } catch (x) { setErr(x); }
  };
  const nonMembers = (users.data ?? []).filter((u) => !members.data?.some((m) => m.user_id === u.id) && !u.disabled);

  return (
    <div>
      <header className="page-head"><div><h1>Admin</h1><p className="muted">People, roles, backups and health checks.</p></div></header>
      <ErrorNote error={err} />
      {note && <div className="note good">{note}</div>}
      <div className="grid-2">
        <div className="stack">
          <Card title={`Members of ${ctx.ws.name}`}>
            <table className="table">
              <thead><tr><th>Person</th><th>Role</th></tr></thead>
              <tbody>
                {members.data?.map((m) => (
                  <tr key={m.user_id}><td>{m.display_name || m.username} <span className="muted small">{m.username}</span></td>
                    <td>{isOwner && m.user_id !== ctx.session.user.id ? (
                      <select value={m.role} onChange={(e) => call(async () => { await api(`/workspaces/${ws}/members`, { method: "PUT", body: { user_id: m.user_id, role: e.target.value === "remove" ? null : e.target.value } }); members.reload(); })}>
                        <option value="owner">owner</option><option value="editor">editor</option><option value="viewer">viewer</option><option value="remove">remove</option>
                      </select>) : <Badge>{m.role}</Badge>}</td></tr>
                ))}
              </tbody>
            </table>
            {isOwner && nonMembers.length > 0 && (
              <div className="row">
                <span className="small muted">Add:</span>
                {nonMembers.map((u) => <button key={u.id} className="small" onClick={() => call(async () => { await api(`/workspaces/${ws}/members`, { method: "PUT", body: { user_id: u.id, role: "viewer" } }); members.reload(); })}>{u.username} as viewer</button>)}
              </div>
            )}
            <p className="muted small">Owners manage people and restricted documents. Editors add and re-index documents and review graph links. Viewers read, ask and study.</p>
          </Card>
          <Card title="New workspace">
            <div className="form-row"><input value={nw} onChange={(e) => setNw(e.target.value)} placeholder="Name" /><button disabled={!nw.trim()} onClick={() => call(async () => { await api("/workspaces", { body: { name: nw } }); setNw(""); await ctx.refreshSession(); }, "Workspace created. Pick it in the sidebar.")}>Create</button></div>
          </Card>
          {isAdmin && (
            <Card title="Accounts">
              <table className="table"><tbody>
                {users.data?.map((u) => (
                  <tr key={u.id}><td>{u.display_name || u.username} <span className="muted small">{u.username}</span> {u.is_admin && <Badge tone="info">admin</Badge>}</td>
                    <td>{u.id !== ctx.session.user.id && <button className="ghost small" onClick={() => call(async () => { await api(`/users/${u.id}`, { method: "PATCH", body: { disabled: !u.disabled } }); users.reload(); })}>{u.disabled ? "Enable" : "Disable"}</button>}</td></tr>
                ))}
              </tbody></table>
              <div className="form-row">
                <input placeholder="username" value={nu.username} onChange={(e) => setNu({ ...nu, username: e.target.value })} />
                <input placeholder="display name" value={nu.display_name} onChange={(e) => setNu({ ...nu, display_name: e.target.value })} />
                <input placeholder="password (10+ characters)" type="password" value={nu.password} onChange={(e) => setNu({ ...nu, password: e.target.value })} autoComplete="new-password" />
                <button onClick={() => call(async () => { await api("/users", { body: nu }); setNu({ username: "", password: "", display_name: "" }); users.reload(); }, "Account created.")}>Add</button>
              </div>
            </Card>
          )}
        </div>
        <div className="stack">
          {isAdmin ? (
            <>
              <Card title="Health check" actions={<><Badge tone={statusTone(doctor.data?.status ?? "")}>{doctor.data?.status ?? "…"}</Badge><button className="ghost small" onClick={() => call(async () => { await api("/admin/doctor/repair", { method: "POST" }); doctor.reload(); }, "Repairs done.")}>Repair</button></>}>
                <ul className="checks">
                  {doctor.data?.checks.map((c) => (
                    <li key={c.check}><span className={`dot ${c.ok ? "good" : c.level}`} /> <b>{c.check}</b> <span className="muted small">{c.detail}</span>{c.fix && <div className="small">Fix: {c.fix}</div>}</li>
                  ))}
                </ul>
              </Card>
              <Card title="Backups" actions={<button className="small" onClick={() => call(async () => { await api("/admin/backups", { method: "POST" }); backups.reload(); }, "Backup created and checksummed.")}>Back up now</button>}>
                {(backups.data ?? []).length === 0 ? <Empty>No backups yet.</Empty> : (
                  <ul className="backups">
                    {backups.data!.map((b) => (
                      <li key={b.name}><code>{b.name}</code> <span className="muted small">{fmtTime(b.created_at)} · {fmtBytes(b.bytes)}</span>
                        <button className="link small" onClick={() => call(async () => { const r = await api<{ ok: boolean; problems: string[] }>(`/admin/backups/${b.name}/verify`, { method: "POST" }); if (!r.ok) throw new Error(r.problems.join("; ")); }, `${b.name} verified: every checksum matches.`)}>Verify</button></li>
                    ))}
                  </ul>
                )}
                <p className="muted small">Restore from the command line: <code>cognivault backup restore NAME --target NEW_FOLDER</code></p>
              </Card>
            </>
          ) : <Card><Empty>Backups and health checks need an administrator.</Empty></Card>}
          <Card title="Export">
            <p className="small">Download this workspace as a zip: document list, graph, study sets, your conversations{isOwner ? " and the original files" : ""}.</p>
            <a className="button" href={`/api/v1/workspaces/${ws}/export`}>Download export</a>
          </Card>
        </div>
      </div>
    </div>
  );
}
