"""``cognivault doctor``: health checks and safe repairs (plan C017).

Checks the database, the lexical index, generations, vectors, stored files,
jobs and optional tools. ``repair=True`` fixes what can be fixed safely
(rebuild missing vectors, rebuild the FTS index, remove orphan files);
without it, the doctor only reports what it would do.
"""

from __future__ import annotations

import shutil

from . import db, ocr
from .backup import rebuild_vectors


def run(vault, repair: bool = False) -> dict:
    conn = vault.conn
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "", fix: str | None = None, level: str = "error"):
        checks.append(
            {"check": name, "ok": ok, "level": "ok" if ok else level, "detail": detail, "fix": None if ok else fix}
        )

    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    add("database integrity", integrity == "ok", integrity)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    add("schema version", version == db.SCHEMA_VERSION, f"{version} (app expects {db.SCHEMA_VERSION})")
    try:
        conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
        add("lexical index", True, "FTS5 integrity check passed")
    except Exception as exc:  # sqlite3.DatabaseError
        add("lexical index", False, str(exc), "rebuild the FTS index")
        if repair:
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")

    bad_active = conn.execute(
        """SELECT COUNT(*) FROM documents d JOIN generations g ON g.id = d.active_generation_id
           WHERE g.state != 'ACTIVE' AND d.deleted_at IS NULL"""
    ).fetchone()[0]
    add(
        "active generations",
        bad_active == 0,
        f"{bad_active} documents point at a non-active generation",
        "re-index the affected documents",
    )
    staged = conn.execute(
        """SELECT COUNT(*) FROM generations g WHERE g.state = 'STAGED' AND NOT EXISTS
           (SELECT 1 FROM jobs j WHERE j.id = g.job_id AND j.state IN ('QUEUED','RUNNING'))"""
    ).fetchone()[0]
    add(
        "abandoned staged generations",
        staged == 0,
        f"{staged} staged generations without a running job",
        "mark them FAILED",
        level="warning",
    )
    if repair and staged:
        with vault.write_lock, vault.db.tx() as c:
            c.execute("""UPDATE generations SET state = 'FAILED' WHERE state = 'STAGED' AND NOT EXISTS
                         (SELECT 1 FROM jobs j WHERE j.id = generations.job_id AND j.state IN ('QUEUED','RUNNING'))""")

    fp = vault.embedder.fingerprint
    missing_vec = conn.execute(
        """SELECT COUNT(*) FROM chunks c JOIN generations g ON g.id = c.generation_id WHERE g.state = 'ACTIVE'
           AND NOT EXISTS (SELECT 1 FROM chunk_vectors v WHERE v.chunk_id = c.id AND v.fingerprint = ?)""",
        (fp,),
    ).fetchone()[0]
    add(
        "vectors for current embedder",
        missing_vec == 0,
        f"{missing_vec} chunks have no {fp} vector",
        "rebuild vectors",
        level="warning",
    )
    if repair and missing_vec:
        rebuild_vectors(vault)

    referenced = {r[0] for r in conn.execute("SELECT blob_sha256 FROM revisions WHERE status != 'PURGED'")}
    missing_files = [d for d in referenced if not vault.blob_path(d).exists()]
    add(
        "stored files present",
        not missing_files,
        f"{len(missing_files)} referenced files are missing",
        "restore from a backup",
    )
    on_disk = (
        {p.name: p for p in vault.settings.blob_dir.rglob("*") if p.is_file() and not p.name.startswith(".")}
        if vault.settings.blob_dir.exists()
        else {}
    )
    all_known = {r[0] for r in conn.execute("SELECT blob_sha256 FROM revisions")}
    orphans = [p for name, p in on_disk.items() if name not in all_known]
    purged = [
        on_disk[d]
        for d in {r[0] for r in conn.execute("SELECT blob_sha256 FROM revisions WHERE status = 'PURGED'")} - referenced
        if d in on_disk
    ]
    add(
        "orphan files",
        not (orphans or purged),
        f"{len(orphans)} unreferenced and {len(purged)} purged files on disk",
        "delete them",
        level="warning",
    )
    if repair:
        for p in orphans + purged:
            p.unlink(missing_ok=True)

    stuck = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE state = 'RUNNING' AND lease_expires_at < ?", (db.utcnow(),)
    ).fetchone()[0]
    add(
        "stuck jobs",
        stuck == 0,
        f"{stuck} running jobs with an expired lease (a worker will reclaim them)",
        "start a worker",
        level="warning",
    )
    failed = conn.execute("SELECT COUNT(*) FROM jobs WHERE state = 'FAILED'").fetchone()[0]
    add("failed jobs", True, f"{failed} failed jobs (see the Jobs panel for reasons)")

    info = vault.embedder.probe()
    if info.get("ok"):
        add("embedder", True, f"{fp} ({info.get('dim', '?')} dimensions)")
    else:
        add(
            "embedder",
            False,
            str(info.get("error", "unavailable")),
            "start the model server or switch to the hashing embedder",
            level="warning",
        )
    has_ocr = ocr.available()
    add(
        "OCR (Tesseract)",
        has_ocr,
        "available" if has_ocr else "not installed: scanned PDFs get no text",
        "install tesseract-ocr (the Docker image includes it)",
        level="warning",
    )
    free = shutil.disk_usage(vault.settings.data_dir).free
    add(
        "free disk space",
        free > 512 * 1024 * 1024,
        f"{free / 1024**3:.1f} GiB free",
        "free up disk space",
        level="warning",
    )

    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("users", "workspaces", "documents", "chunks", "jobs", "graph_nodes")
    }
    worst = (
        "error"
        if any(c["level"] == "error" for c in checks)
        else ("warning" if any(c["level"] == "warning" for c in checks) else "ok")
    )
    return {"status": worst, "repaired": repair, "checks": checks, "counts": counts}
