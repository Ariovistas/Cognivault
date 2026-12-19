"""Backups, verification and restore (plan C016).

A backup is a directory::

    backups/20261218T101500Z-ab12cd/
        manifest.json   format, schema version, embedder, counts, sha256 of every file
        cognivault.db   consistent copy made with SQLite's online backup API
        blobs/          the original files that the database refers to

Vectors are derived data, so they are stripped from the copy to keep it small
and rebuilt on restore with whichever embedder is configured then. The
directory is written under a temporary name and renamed when complete, so a
crash never leaves a half-written backup that looks finished.

Restore only writes into an empty directory and refuses a backup whose
schema is newer than this version of Cognivault.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from . import __version__, db
from .config import Settings

FORMAT = "cognivault-backup-v1"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def create(vault, keep: int | None = None) -> dict:
    s = vault.settings
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    tmp = s.backup_dir / f".tmp-{name}"
    final = s.backup_dir / name
    tmp.mkdir()
    vault.paused.set()  # the worker finishes its current stage and waits
    try:
        with vault.write_lock:
            dest = sqlite3.connect(tmp / "cognivault.db")
            vault.conn.backup(dest)
            dest.close()
        copy = sqlite3.connect(tmp / "cognivault.db")
        copy.row_factory = sqlite3.Row
        copy.execute("DELETE FROM chunk_vectors")
        copy.execute("DELETE FROM sessions")  # never carry live login sessions into a backup
        copy.commit()
        copy.execute("VACUUM")
        counts = {
            t: copy.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in (
                "users",
                "workspaces",
                "documents",
                "revisions",
                "pages",
                "chunks",
                "generations",
                "conversations",
                "study_items",
                "graph_nodes",
                "graph_edges",
            )
        }
        schema = copy.execute("PRAGMA user_version").fetchone()[0]
        digests = [r[0] for r in copy.execute("SELECT DISTINCT blob_sha256 FROM revisions WHERE status != 'PURGED'")]
        copy.close()
        for d in digests:
            src = vault.blob_path(d)
            if src.exists():
                target = tmp / "blobs" / d[:2] / d
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
    finally:
        vault.paused.clear()
    files = {}
    for p in sorted(tmp.rglob("*")):
        if p.is_file():
            files[str(p.relative_to(tmp))] = {"sha256": _sha256_file(p), "bytes": p.stat().st_size}
    manifest = {
        "format": FORMAT,
        "created_at": db.utcnow(),
        "app_version": __version__,
        "schema_version": schema,
        "embedder": vault.embedder.fingerprint,
        "pipeline": vault.pipeline_fingerprint,
        "counts": counts,
        "files": files,
    }
    (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2))
    with open(tmp / "manifest.json", "rb") as fh:
        os.fsync(fh.fileno())
    os.replace(tmp, final)
    prune(s, keep if keep is not None else s.backup_keep)
    return {
        "name": name,
        "path": str(final),
        **{k: manifest[k] for k in ("created_at", "schema_version", "counts")},
        "bytes": sum(f["bytes"] for f in files.values()),
    }


def list_backups(settings: Settings) -> list[dict]:
    out = []
    if not settings.backup_dir.exists():
        return out
    for p in sorted(settings.backup_dir.iterdir(), reverse=True):
        mf = p / "manifest.json"
        if p.name.startswith(".") or not mf.exists():
            continue
        m = json.loads(mf.read_text())
        out.append(
            {
                "name": p.name,
                "created_at": m["created_at"],
                "schema_version": m["schema_version"],
                "counts": m["counts"],
                "bytes": sum(f["bytes"] for f in m["files"].values()),
            }
        )
    return out


def prune(settings: Settings, keep: int) -> list[str]:
    removed = []
    for b in list_backups(settings)[max(1, keep) :]:
        shutil.rmtree(settings.backup_dir / b["name"], ignore_errors=True)
        removed.append(b["name"])
    for p in settings.backup_dir.glob(".tmp-*"):
        shutil.rmtree(p, ignore_errors=True)
    return removed


def verify(path: str | Path) -> dict:
    path = Path(path)
    problems = []
    mf = path / "manifest.json"
    if not mf.exists():
        return {"ok": False, "problems": ["manifest.json is missing"]}
    m = json.loads(mf.read_text())
    if m.get("format") != FORMAT:
        problems.append(f"unknown backup format {m.get('format')!r}")
    for rel, meta in m.get("files", {}).items():
        p = path / rel
        if not p.exists():
            problems.append(f"missing file {rel}")
        elif _sha256_file(p) != meta["sha256"]:
            problems.append(f"checksum mismatch for {rel}")
    dbp = path / "cognivault.db"
    if dbp.exists():
        con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                problems.append(f"database integrity: {ok}")
        finally:
            con.close()
    if m.get("schema_version", 0) > db.SCHEMA_VERSION:
        problems.append(f"backup schema {m['schema_version']} is newer than this app ({db.SCHEMA_VERSION})")
    return {
        "ok": not problems,
        "problems": problems,
        "manifest": {k: m.get(k) for k in ("created_at", "app_version", "schema_version", "embedder", "counts")},
    }


def restore(path: str | Path, target_dir: str | Path, settings: Settings | None = None) -> dict:
    """Restore into an empty directory, then rebuild vectors with the configured embedder."""
    from .vault import Vault

    path, target = Path(path), Path(target_dir)
    report = verify(path)
    if not report["ok"]:
        raise ValueError("The backup failed verification: " + "; ".join(report["problems"]))
    if target.exists() and any(target.iterdir()):
        raise FileExistsError(f"{target} is not empty; restore only writes into an empty directory.")
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path / "cognivault.db", target / "cognivault.db")
    if (path / "blobs").exists():
        shutil.copytree(path / "blobs", target / "blobs")
    settings = (settings or Settings()).with_(data_dir=target)
    vault = Vault(settings)
    try:
        rebuilt = rebuild_vectors(vault)
    finally:
        vault.close()
    manifest = report["manifest"]
    return {
        "restored_to": str(target),
        "vectors_rebuilt": rebuilt,
        "embedder_then": manifest["embedder"],
        "embedder_now": rebuilt["fingerprint"],
        "counts": manifest["counts"],
    }


def rebuild_vectors(vault) -> dict:
    """Embed every chunk of every active generation that has no vector for the current embedder."""
    fp = vault.embedder.fingerprint
    rows = vault.conn.execute(
        """SELECT c.id, c.heading, c.text FROM chunks c JOIN generations g ON g.id = c.generation_id
           WHERE g.state = 'ACTIVE' AND NOT EXISTS
           (SELECT 1 FROM chunk_vectors v WHERE v.chunk_id = c.id AND v.fingerprint = ?) ORDER BY c.id""",
        (fp,),
    ).fetchall()
    for i in range(0, len(rows), 64):
        part = rows[i : i + 64]
        mat = vault.embedder.embed([(f"{r['heading']}\n" if r["heading"] else "") + r["text"] for r in part])
        with vault.write_lock, vault.db.tx() as conn:
            for r, vec in zip(part, mat):
                conn.execute(
                    "INSERT OR REPLACE INTO chunk_vectors (chunk_id, fingerprint, dim, vec) VALUES (?,?,?,?)",
                    (r["id"], fp, mat.shape[1], np.asarray(vec, dtype=np.float32).tobytes()),
                )
    return {"chunks": len(rows), "fingerprint": fp}
