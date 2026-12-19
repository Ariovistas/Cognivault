import { useState, type FormEvent } from "react";
import { api, type Session } from "../api";
import { ErrorNote } from "../ui";

export default function AuthPage({ needsSetup, onSignedIn }: { needsSetup: boolean; onSignedIn: (s: Session) => void }) {
  const [f, setF] = useState({ code: "", username: "", password: "", display_name: "", workspace: "My library" });
  const [err, setErr] = useState<unknown>();
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(undefined);
    try {
      const s = needsSetup
        ? await api<Session>("/setup", { body: f })
        : await api<Session>("/session", { body: { username: f.username, password: f.password } });
      onSignedIn(s);
    } catch (x) {
      setErr(x);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <form className="card auth-card" onSubmit={submit}>
        <div className="brand big"><img src="/favicon.svg" alt="" /><div><strong>Cognivault</strong><small>Answers from your own documents, with sources.</small></div></div>
        <h2>{needsSetup ? "Set up this vault" : "Sign in"}</h2>
        {needsSetup && (
          <>
            <p className="muted">Enter the one-time setup code from <code>bootstrap-code.txt</code> in the data folder, then create the first administrator.</p>
            <label>Setup code<input value={f.code} onChange={set("code")} autoComplete="off" required /></label>
          </>
        )}
        <label>Username<input value={f.username} onChange={set("username")} autoComplete="username" required /></label>
        <label>Password<input type="password" value={f.password} onChange={set("password")} autoComplete={needsSetup ? "new-password" : "current-password"} required minLength={needsSetup ? 10 : 1} /></label>
        {needsSetup && (
          <>
            <label>Display name<input value={f.display_name} onChange={set("display_name")} /></label>
            <label>First workspace<input value={f.workspace} onChange={set("workspace")} required /></label>
          </>
        )}
        <ErrorNote error={err} />
        <button className="primary" disabled={busy}>{busy ? "Working…" : needsSetup ? "Create administrator" : "Sign in"}</button>
        {!needsSetup && <p className="muted small">Running the demo? Sign in as <code>demo-owner</code>, <code>demo-editor</code> or <code>demo-viewer</code>.</p>}
      </form>
    </div>
  );
}
