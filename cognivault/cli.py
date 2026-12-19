"""Command line: ``cognivault <command>`` (or ``python -m cognivault``).

The command line is a local administration tool: whoever can run it can read
the data folder anyway, so by default it acts as the workspace owner. Pass
``--as USER`` to act with a user's own role and grants instead.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import __version__, auth, backup, doctor, evaluate, graph, policy, study
from .answer import answer
from .config import get_settings
from .export import export_workspace
from .jobs import Worker
from .search import Searcher
from .vault import Vault

ROOT = Path(__file__).resolve().parent.parent


def _samples() -> Path:
    """Sample documents and eval cases: the repo copy, or COGNIVAULT_SAMPLE_DIR (used by the Docker image)."""
    return Path(os.environ.get("COGNIVAULT_SAMPLE_DIR") or ROOT / "sample_data")


DEMO_PASSWORD = "demo-password-not-secret"  # documented demo-only value; never use for real data
DEMO_USERS = [
    ("demo-owner", "Dana (owner)", "owner"),
    ("demo-editor", "Eli (editor)", "editor"),
    ("demo-viewer", "Vic (viewer)", "viewer"),
]
DEMO_WORKSPACE = "Demo library"
RESTRICTED_DEMO_DOC = "course-handbook-2026.md"


def _out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _vault(args) -> Vault:
    s = get_settings()
    if getattr(args, "data", None):
        s = s.with_(data_dir=Path(args.data))
    problems = s.validate()
    if problems:
        raise SystemExit("Invalid configuration: " + "; ".join(problems))
    return Vault(s)


def _actor(v: Vault, args) -> policy.Actor:
    """Resolve --workspace (name or id) and --as (user name)."""
    ws = getattr(args, "workspace", None)
    if ws is None:
        row = v.conn.execute("SELECT id FROM workspaces ORDER BY id LIMIT 1").fetchone()
        if row is None:
            raise SystemExit("No workspace yet. Run `cognivault demo`, or `cognivault workspace create NAME`.")
        ws_id = row[0]
    elif str(ws).isdigit():
        ws_id = int(ws)
    else:
        ws_id = policy.workspace_by_name(v.conn, ws)
        if ws_id is None:
            raise SystemExit(f"No workspace named {ws!r}.")
    who = getattr(args, "as_user", None)
    if not who:
        return policy.Actor.system(ws_id)
    user = auth.find_user(v.conn, who)
    if user is None:
        raise SystemExit(f"No user named {who!r}.")
    return policy.actor_for(v.conn, user.id, user.username, ws_id)


def _password(prompt: str = "Password: ") -> str:
    env = os.environ.get("COGNIVAULT_NEW_PASSWORD")
    if env:
        return env
    first = getpass.getpass(prompt)
    if getpass.getpass("Repeat: ") != first:
        raise SystemExit("The passwords do not match.")
    return first


def _wait(v: Vault) -> int:
    return Worker(v, name="cli").run_until_idle(wait_for_backoff=True)


def _files(paths: list[str]) -> list[Path]:
    from .parsers import SUPPORTED

    found: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            found += sorted(f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in SUPPORTED)
        elif p.is_file():
            found.append(p)
        else:
            raise SystemExit(f"Not found: {p}")
    return found


def _ingest(v: Vault, actor: policy.Actor, paths: list[Path], quiet: bool = False) -> list[dict]:
    results = []
    for f in paths:
        res = v.submit_upload(actor, f.name, f.read_bytes())
        results.append(res.as_dict() | {"file": f.name})
        if not quiet:
            print(f"  {res.status:<14} {f.name}")
    return results


# ------------------------------------------------------------------ commands
def cmd_init(args):
    v = _vault(args)
    if auth.user_count(v.conn) == 0:
        code = auth.ensure_bootstrap_code(v.settings.data_dir)
        print(f"Data folder: {v.settings.data_dir}")
        print(f"Setup code:  {code}")
        print("Open the web app (cognivault serve) and enter this code to create the first owner,")
        print("or run `cognivault user add NAME --admin`.")
    else:
        print(f"Already set up ({auth.user_count(v.conn)} users) in {v.settings.data_dir}.")


def cmd_user_add(args):
    v = _vault(args)
    user = auth.create_user(v.db, args.username, _password(), args.display_name or "", args.admin)
    _out(user.public())


def cmd_user_list(args):
    _out(auth.list_users(_vault(args).conn))


def cmd_workspace_create(args):
    v = _vault(args)
    owner = auth.find_user(v.conn, args.owner) if args.owner else None
    if args.owner and owner is None:
        raise SystemExit(f"No user named {args.owner!r}.")
    ws = policy.create_workspace(v.db, args.name, owner.id if owner else None)
    _out({"id": ws, "name": args.name, "owner": args.owner})


def cmd_workspace_member(args):
    v = _vault(args)
    user = auth.find_user(v.conn, args.username)
    if user is None:
        raise SystemExit(f"No user named {args.username!r}.")
    actor = _actor(v, args)
    policy.set_member(v.db, actor, user.id, None if args.role == "remove" else args.role)
    _out(policy.list_members(v.conn, actor))


def cmd_ingest(args):
    v = _vault(args)
    actor = _actor(v, args)
    files = _files(args.paths)
    print(f"Submitting {len(files)} file(s):")
    _ingest(v, actor, files)
    if not args.no_wait:
        t0 = time.perf_counter()
        n = _wait(v)
        print(f"Processed {n} job(s) in {time.perf_counter() - t0:.1f}s.")
        cmd_list(args, v)


def cmd_list(args, v: Vault | None = None):
    v = v or _vault(args)
    docs = v.list_documents(_actor(v, args))
    if getattr(args, "json", False):
        return _out(docs)
    print(f"{'ID':>4}  {'STATUS':<10} {'PAGES':>5} {'CHUNKS':>6}  NAME")
    for d in docs:
        print(
            f"{d['id']:>4}  {d['status']:<10} {d['pages'] or 0:>5} {d['chunks'] or 0:>6}  {d['name']}"
            + (f"   ({d['error']})" if d.get("error") else "")
        )


def cmd_jobs(args):
    v = _vault(args)
    _out(v.list_jobs(_actor(v, args), args.limit))


def cmd_search(args):
    v = _vault(args)
    res = Searcher(v).search(
        _actor(v, args),
        args.query,
        args.mode,
        args.k,
        rerank=None if args.rerank else False,
        use_graph=args.graph,
        explain=args.explain,
    )
    if args.json:
        return _out(res)
    for i, h in enumerate(res["results"], 1):
        print(f"{i:>2}. [{h['score']:.3f}] {h['document']} ({h['page_label']})  {h['heading'] or ''}")
        print("     " + h["text"][:160].replace("\n", " "))
    print(f"   ({res['mode']}, {res['timings'].get('total_ms', 0):.1f} ms)")


def _print_answer(res: dict) -> None:
    print(f"[{res['status']}] {res['answer']}")
    if res.get("reason"):
        print(f"  reason: {res['reason']}")
    for e in res.get("evidence", []):
        if e.get("cited"):
            print(f"  [{e['id']}] {e['document']} ({e['page_label']}): {e['text'][:110]}...".replace("\n", " "))


def cmd_ask(args):
    v = _vault(args)
    res = answer(v, _actor(v, args), args.question, args.mode, use_graph=args.graph, generator=args.generator)
    return _out(res) if args.json else _print_answer(res)


def cmd_study(args):
    v = _vault(args)
    actor = _actor(v, args)
    if args.action == "generate":
        res = study.generate(v.db, actor, args.name, cards=args.cards, quizzes=args.quizzes, seed=args.seed)
        if args.accept:
            for item in res["items"]:
                study.update_item(v.db, actor, item["id"], "accepted")
            res = study.get_set(v.conn, actor, res["id"])
        _out(res)
    elif args.action == "due":
        _out(study.due(v.conn, actor))
    else:
        _out(study.stats(v.conn, actor))


def cmd_graph(args):
    v = _vault(args)
    actor = _actor(v, args)
    if args.rebuild:
        _out(graph.rebuild(v.db, actor.workspace_id))
    res = graph.view(v.conn, actor, args.focus, args.depth, max(args.limit, 60))
    if args.json:
        return _out(res)
    names = {n["id"]: n["label"] for n in res["nodes"]}
    print(f"{len(res['nodes'])} concepts, {len(res['edges'])} links")
    for e in sorted(res["edges"], key=lambda e: -e["weight"])[: args.limit]:
        print(f"  {names.get(e['src'], e['src'])} --{e['relation']}({e['weight']})--> {names.get(e['dst'], e['dst'])}")


def cmd_eval(args):
    v = _vault(args)
    cases = evaluate.load_cases(args.cases)
    report = evaluate.run(v, _actor(v, args), cases, args.split, args.configs, not args.no_answers)
    md = evaluate.to_markdown(report)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"Wrote {args.out}")
    if args.json:
        _out(report)
    else:
        print(md)
    if args.fail_under is not None:
        best = max(r["recall@10"] for r in report["retrieval"].values())
        if best < args.fail_under:
            print(f"error: Recall@10 {best:.3f} is under {args.fail_under}.", file=sys.stderr)
            raise SystemExit(1)


def cmd_backup(args):
    v = _vault(args)
    if args.action == "create":
        _out(backup.create(v))
    elif args.action == "list":
        _out(backup.list_backups(v.settings))
    elif args.action in ("verify", "restore") and not args.path:
        raise SystemExit(f"backup {args.action} needs a backup name or folder (see `cognivault backup list`).")
    elif args.action == "verify":
        res = backup.verify(_backup_path(v, args.path))
        _out(res)
        if not res["ok"]:
            raise SystemExit(1)
    elif args.action == "restore":
        if not args.target:
            raise SystemExit("restore needs --target DIR (an empty folder).")
        _out(backup.restore(_backup_path(v, args.path), args.target, v.settings))


def _backup_path(v, given: str) -> Path:
    """Accept a folder path or just a backup's name from `backup list`."""
    path = Path(given)
    if not path.is_dir() and "/" not in given and (v.settings.backup_dir / given).is_dir():
        return v.settings.backup_dir / given
    return path


def cmd_export(args):
    v = _vault(args)
    data = export_workspace(v, _actor(v, args), args.sources)
    Path(args.out).write_bytes(data)
    print(f"Wrote {args.out} ({len(data) / 1024:.0f} KB)")


def cmd_doctor(args):
    res = doctor.run(_vault(args), repair=args.repair)
    if args.json:
        _out(res)
    else:
        for c in res["checks"]:
            mark = {"ok": "ok  ", "warning": "warn", "error": "FAIL"}.get(c["level"], c["level"])
            print(f"[{mark}] {c['check']}: {c['detail']}" + (f"  (fix: {c['fix']})" if c.get("fix") else ""))
        print(f"overall: {res['status']}")
    if res["status"] == "error":
        raise SystemExit(1)


def cmd_worker(args):
    import threading

    v = _vault(args)
    stop = threading.Event()
    print("Worker running. Ctrl+C to stop.")
    try:
        Worker(v).run_forever(stop)
    except KeyboardInterrupt:
        stop.set()


def cmd_serve(args):
    import uvicorn

    from .api import create_app

    v = _vault(args)
    if args.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("COGNIVAULT_ALLOWED_HOSTS"):
        print("Note: listening beyond this computer. Put Cognivault behind HTTPS and set COGNIVAULT_ALLOWED_HOSTS.")
    if auth.user_count(v.conn) == 0:
        code = auth.ensure_bootstrap_code(v.settings.data_dir)
        print(f"First run. Open http://{args.host}:{args.port}/ and enter the setup code: {code}")
    uvicorn.run(create_app(vault=v), host=args.host, port=args.port, log_level="warning")


def cmd_demo(args):
    """Seed a demo library with three users, sample documents, a study set and an evaluation run."""
    v = _vault(args)
    if args.reset:
        data = v.settings.data_dir
        v.close()
        if data.exists() and (data / "cognivault.db").exists():
            shutil.rmtree(data)
        v = _vault(args)
    if policy.workspace_by_name(v.conn, DEMO_WORKSPACE):
        raise SystemExit(f"The demo is already set up in {v.settings.data_dir}. Use --reset to start over.")
    docs_dir = Path(args.docs) if args.docs else _samples() / "docs"
    cases = Path(args.cases) if args.cases else _samples() / "eval_cases.json"
    print(f"Cognivault {__version__} demo -> {v.settings.data_dir}")

    users = {}
    for name, display, _ in DEMO_USERS:
        users[name] = auth.find_user(v.conn, name) or auth.create_user(
            v.db, name, DEMO_PASSWORD, display, is_admin=name == "demo-owner"
        )
    ws = policy.create_workspace(v.db, DEMO_WORKSPACE, users["demo-owner"].id)
    owner = policy.actor_for(v.conn, users["demo-owner"].id, "demo-owner", ws)
    for name, _, role in DEMO_USERS[1:]:
        policy.set_member(v.db, owner, users[name].id, role)
    print(f"1. Users {', '.join(u for u, _, _ in DEMO_USERS)} (password: {DEMO_PASSWORD}) in '{DEMO_WORKSPACE}'")

    files = _files([str(docs_dir)])
    print(f"2. Ingesting {len(files)} sample documents")
    _ingest(v, owner, files, quiet=True)
    t0 = time.perf_counter()
    _wait(v)
    docs = v.list_documents(owner)
    active = sum(d["status"] == "active" for d in docs)
    print(
        f"   {active}/{len(docs)} active, {sum(d['chunks'] or 0 for d in docs)} chunks "
        f"in {time.perf_counter() - t0:.1f}s"
    )
    restricted = next((d for d in docs if d["name"].startswith(RESTRICTED_DEMO_DOC.rsplit(".", 1)[0])), None)
    if restricted:
        policy.set_grants(v.db, owner, restricted["id"], False, [users["demo-editor"].id])
        print(f"   '{restricted['name']}' is shared with demo-editor only (demo-viewer cannot see it)")

    print("3. Questions")
    s = Searcher(v)
    for q in ["What is a stack?", "What is the weight of the final exam?", "What is the capital of France?"]:
        res = answer(v, owner, q, searcher=s)
        print(f"   Q: {q}\n   -> [{res['status']}] {(res['answer'] or res['reason'])[:150]}")
    viewer = policy.actor_for(v.conn, users["demo-viewer"].id, "demo-viewer", ws)
    res = answer(v, viewer, "What is the weight of the final exam?", searcher=s)
    print(f"   As demo-viewer: [{res['status']}] {res['answer'][:150]}")

    st = study.generate(v.db, owner, "Demo study set", cards=8, quizzes=4, seed=7)
    for item in st["items"]:
        study.update_item(v.db, owner, item["id"], "accepted")
    print(f"4. Study set with {len(st['items'])} items (accepted)")

    g = graph.view(v.conn, owner, None, 2, 60)
    print(f"5. Knowledge graph: {len(g['nodes'])} concepts, {len(g['edges'])} links")

    if cases.exists() and not args.skip_eval:
        report = evaluate.run(v, owner, evaluate.load_cases(cases), "all")
        print("6. Evaluation (all cases):")
        for name, r in report["retrieval"].items():
            print(f"   {name:<22} Recall@10 {r['recall@10']:.3f}  MRR {r['mrr@10']:.3f}  nDCG@10 {r['ndcg@10']:.3f}")
        if report.get("answers"):
            print("   answers: " + ", ".join(f"{k} {a['correct']}/{a['cases']}" for k, a in report["answers"].items()))
    print(f"\nDone. Start the web app with:  cognivault serve --data {v.settings.data_dir}")
    print("Sign in as demo-owner, demo-editor or demo-viewer with the demo password above.")
    print("Command-line study reviews are per user: cognivault study due --as demo-owner")


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cognivault", description="Private, cited study library.")
    p.add_argument("--version", action="version", version=f"cognivault {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", help="data folder (default: $COGNIVAULT_DATA or ./.cognivault)")
    scoped = argparse.ArgumentParser(add_help=False, parents=[common])
    scoped.add_argument("--workspace", "-w", help="workspace name or id (default: the first one)")
    scoped.add_argument("--as", dest="as_user", help="act as this user instead of the local owner")
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    sub.add_parser("init", parents=[common], help="create the data folder and print the setup code").set_defaults(
        func=cmd_init
    )

    user = sub.add_parser("user", help="manage accounts").add_subparsers(dest="action", required=True)
    ua = user.add_parser(
        "add", parents=[common], help="add a user (password from a prompt or $COGNIVAULT_NEW_PASSWORD)"
    )
    ua.add_argument("username")
    ua.add_argument("--display-name")
    ua.add_argument("--admin", action="store_true")
    ua.set_defaults(func=cmd_user_add)
    user.add_parser("list", parents=[common]).set_defaults(func=cmd_user_list)

    wsp = sub.add_parser("workspace", help="manage workspaces").add_subparsers(dest="action", required=True)
    wc = wsp.add_parser("create", parents=[common])
    wc.add_argument("name")
    wc.add_argument("--owner")
    wc.set_defaults(func=cmd_workspace_create)
    wm = wsp.add_parser("member", parents=[scoped], help="add, change or remove a member")
    wm.add_argument("username")
    wm.add_argument("role", choices=["owner", "editor", "viewer", "remove"])
    wm.set_defaults(func=cmd_workspace_member)

    ing = sub.add_parser("ingest", parents=[scoped], help="add files or folders and index them")
    ing.add_argument("paths", nargs="+")
    ing.add_argument("--no-wait", action="store_true", help="queue only; a worker indexes later")
    ing.set_defaults(func=cmd_ingest)

    ls = sub.add_parser("list", parents=[scoped], help="list documents")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_list)

    jb = sub.add_parser("jobs", parents=[scoped], help="list recent jobs")
    jb.add_argument("--limit", type=int, default=20)
    jb.set_defaults(func=cmd_jobs)

    for name, func, helptext in (("search", cmd_search, "search the library"), ("ask", cmd_ask, "ask a question")):
        sp = sub.add_parser(name, parents=[scoped], help=helptext)
        sp.add_argument("query" if name == "search" else "question")
        sp.add_argument("--mode", choices=["lexical", "dense", "hybrid"], default="hybrid")
        sp.add_argument("--graph", action="store_true", help="add the knowledge-graph lane")
        sp.add_argument("--json", action="store_true")
        if name == "search":
            sp.add_argument("-k", type=int, default=5)
            sp.add_argument("--no-rerank", dest="rerank", action="store_false")
            sp.add_argument("--explain", action="store_true")
        else:
            sp.add_argument("--generator", choices=["extractive", "llm"])
        sp.set_defaults(func=func)

    stp = sub.add_parser("study", parents=[scoped], help="study sets")
    stp.add_argument("action", choices=["generate", "due", "stats"])
    stp.add_argument("--name", default="Study set")
    stp.add_argument("--cards", type=int, default=10)
    stp.add_argument("--quizzes", type=int, default=5)
    stp.add_argument("--seed", type=int)
    stp.add_argument("--accept", action="store_true", help="accept every generated item")
    stp.set_defaults(func=cmd_study)

    gp = sub.add_parser("graph", parents=[scoped], help="show the knowledge graph")
    gp.add_argument("--focus")
    gp.add_argument("--depth", type=int, default=2)
    gp.add_argument("--limit", type=int, default=25)
    gp.add_argument("--rebuild", action="store_true")
    gp.add_argument("--json", action="store_true")
    gp.set_defaults(func=cmd_graph)

    ev = sub.add_parser("eval", parents=[scoped], help="run the evaluation suite")
    ev.add_argument("--cases", default=str(_samples() / "eval_cases.json"))
    ev.add_argument("--split", choices=["all", "dev", "test"], default="all")
    ev.add_argument("--configs", nargs="+", choices=list(evaluate.CONFIGS))
    ev.add_argument("--no-answers", action="store_true")
    ev.add_argument("--out", help="write the Markdown report here")
    ev.add_argument("--fail-under", type=float, help="exit 1 if the best Recall@10 is below this")
    ev.add_argument("--json", action="store_true")
    ev.set_defaults(func=cmd_eval)

    bk = sub.add_parser("backup", parents=[common], help="create, list, verify or restore backups")
    bk.add_argument("action", choices=["create", "list", "verify", "restore"])
    bk.add_argument("path", nargs="?")
    bk.add_argument("--target")
    bk.set_defaults(func=cmd_backup)

    ex = sub.add_parser("export", parents=[scoped], help="export a workspace as a zip")
    ex.add_argument("out")
    ex.add_argument("--sources", action=argparse.BooleanOptionalAction, default=None)
    ex.set_defaults(func=cmd_export)

    dr = sub.add_parser("doctor", parents=[common], help="check (and optionally repair) the data folder")
    dr.add_argument("--repair", action="store_true")
    dr.add_argument("--json", action="store_true")
    dr.set_defaults(func=cmd_doctor)

    sub.add_parser("worker", parents=[common], help="run a standalone job worker").set_defaults(func=cmd_worker)

    sv = sub.add_parser("serve", parents=[common], help="run the web app and API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.set_defaults(func=cmd_serve)

    dm = sub.add_parser("demo", parents=[common], help="seed a demo library and print a tour")
    dm.add_argument("--reset", action="store_true", help="delete the data folder first")
    dm.add_argument("--docs")
    dm.add_argument("--cases")
    dm.add_argument("--skip-eval", action="store_true")
    dm.set_defaults(func=cmd_demo)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except BrokenPipeError:  # e.g. `cognivault list --json | head`
        sys.stderr.close()
        return 0
    except (ValueError, LookupError, PermissionError, auth.AuthError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except policy.Forbidden as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except SystemExit as exc:  # commands exit with a message or a status code
        if isinstance(exc.code, str):
            print(f"error: {exc.code}", file=sys.stderr)
            return 2
        return exc.code or 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
