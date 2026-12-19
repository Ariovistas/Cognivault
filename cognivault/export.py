"""Export a workspace as a portable ZIP (plan C016).

The archive holds JSON for machines and Markdown for people: the document
list, the reader's own conversations and study sets, the reviewed concept
graph and evaluation runs. Original files are included only for workspace
owners, and only for documents the reader can see.
"""

from __future__ import annotations

import io
import json
import zipfile

from . import __version__, db, policy
from . import conversations as convs
from . import graph as graphmod
from . import study as studymod
from .evaluate import list_runs
from .policy import Actor


def _conversation_md(c: dict) -> str:
    out = [f"# {c['title']}", ""]
    for t in c["turns"]:
        if t["hidden"]:
            out += [f"## Turn {t['seq']}", "", f"_{t['hidden']}_", ""]
            continue
        r = t["result"]
        out += [f"## {t['question']}", "", r.get("answer") or f"_{r.get('reason')}_", ""]
        for e in r.get("evidence", []):
            if e.get("cited"):
                out.append(f"- [{e['id']}] {e['document']}, {e['page_label']}, characters {e['start']}–{e['end']}")
        out.append("")
    return "\n".join(out)


def export_workspace(vault, actor: Actor, include_sources: bool | None = None) -> bytes:
    conn = vault.conn
    if include_sources is None:
        include_sources = actor.role == "owner"
    if include_sources:
        policy.require(actor, "owner")
    docs = vault.list_documents(actor)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        manifest = {
            "format": "cognivault-export-v1",
            "app_version": __version__,
            "created_at": db.utcnow(),
            "workspace_id": actor.workspace_id,
            "exported_by": actor.username,
            "documents": len(docs),
            "includes_sources": include_sources,
        }
        z.writestr("manifest.json", json.dumps(manifest, indent=2))
        z.writestr("documents.json", json.dumps(docs, indent=2))
        for c in convs.list_for(conn, actor):
            full = convs.get(conn, actor, c["id"])
            z.writestr(f"conversations/{c['id']}.json", json.dumps(full, indent=2))
            z.writestr(f"conversations/{c['id']}.md", _conversation_md(full))
        sets = [studymod.get_set(conn, actor, s["id"]) for s in studymod.list_sets(conn, actor)]
        z.writestr("study_sets.json", json.dumps(sets, indent=2))
        z.writestr("graph.json", json.dumps(graphmod.view(conn, actor, limit=200), indent=2))
        z.writestr("evaluation_runs.json", json.dumps(list_runs(conn, actor), indent=2))
        if include_sources:
            for d in docs:
                rev = conn.execute(
                    "SELECT blob_sha256, source_label FROM revisions WHERE id = ?", (d["revision_id"],)
                ).fetchone()
                if rev and vault.blob_path(rev["blob_sha256"]).exists():
                    z.writestr(f"sources/{d['id']}-{d['name']}", vault.read_blob(rev["blob_sha256"]))
        z.writestr(
            "README.txt",
            "Cognivault workspace export.\n\nJSON files are for machines; the Markdown files "
            "under conversations/ are readable as they are.\n",
        )
    with vault.write_lock, vault.db.tx() as c:
        db.audit(
            c,
            "workspace.export",
            workspace_id=actor.workspace_id,
            user_id=actor.user_id,
            detail={"sources": include_sources},
        )
    return buf.getvalue()
