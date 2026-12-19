"""The workspace store: intake, immutable revisions, documents and page access.

Uploads are validated, hashed and written to a content-addressed blob store
(fsync + atomic rename), then one transaction records the revision and a
durable ``ingest`` job. Parsing, chunking, embedding and activation happen
in the job worker (``jobs.py``), so the API answers at once with 202 and the
job's progress can be followed, cancelled or retried.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from . import db, policy
from .chunker import CHUNK_POLICY
from .config import Settings, get_settings
from .embeddings import get_embedder
from .parsers import NORMALIZATION_VERSION, SUPPORTED, UnsupportedFormat, check_signature, clean_display_name
from .policy import Actor, NotFound


class TooLarge(ValueError):
    pass


class QuotaExceeded(ValueError):
    pass


class QueueFull(RuntimeError):
    pass


@dataclass
class Submitted:
    status: str  # "queued" | "unchanged" | "already_queued"
    document_id: int
    revision_id: int
    job_id: int | None

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class Vault:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = db.Database(self.settings.db_path)
        self.embedder = get_embedder(self.settings)
        self.write_lock = threading.RLock()
        self.paused = threading.Event()  # set while a backup is being taken
        self.fault_hook = None  # tests: callable(stage) that may raise

    @property
    def conn(self):
        return self.db.conn

    @property
    def pipeline_fingerprint(self) -> str:
        return f"{self.embedder.fingerprint}|{CHUNK_POLICY}-{self.settings.chunk_chars}|{NORMALIZATION_VERSION}"

    def close(self) -> None:
        self.db.close()

    # ---------- blobs ----------
    def blob_path(self, digest: str) -> Path:
        return self.settings.blob_dir / digest[:2] / digest

    def store_blob(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        target = self.blob_path(digest)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".upload-")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)  # atomic rename; a crash before the DB insert leaves only an orphan
        return digest

    def read_blob(self, digest: str) -> bytes:
        data = self.blob_path(digest).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError(f"Stored file {digest[:12]} failed its integrity check.")
        return data

    # ---------- intake ----------
    def workspace_bytes(self, workspace_id: int) -> int:
        row = self.conn.execute(
            """SELECT COALESCE(SUM(r.bytes), 0) FROM revisions r JOIN documents d ON d.id = r.document_id
               WHERE d.workspace_id = ? AND d.deleted_at IS NULL AND r.status != 'PURGED'""",
            (workspace_id,),
        ).fetchone()
        return int(row[0])

    def submit_upload(
        self,
        actor: Actor,
        filename: str,
        data: bytes,
        display_name: str | None = None,
        shared: bool = True,
        idempotency_key: str | None = None,
    ) -> Submitted:
        policy.require(actor, "editor")
        ws = actor.workspace_id
        if idempotency_key:
            key = idempotency_key.strip()[:120]
            row = self.conn.execute(
                "SELECT response_json FROM idempotency_keys WHERE workspace_id = ? AND key = ?", (ws, key)
            ).fetchone()
            if row:
                return Submitted(**json.loads(row[0]))
        if len(data) > self.settings.max_upload_bytes:
            raise TooLarge(f"File is larger than {self.settings.max_upload_bytes // (1024 * 1024)} MiB.")
        ext = Path(filename).suffix.lower()
        if ext not in SUPPORTED:
            raise UnsupportedFormat(
                f"Unsupported file type '{ext or filename}'. Supported: {', '.join(sorted(SUPPORTED))}"
            )
        check_signature(ext, data)
        name = clean_display_name(display_name or filename)
        if Path(name).suffix.lower() != ext:
            name += ext
        if self.workspace_bytes(ws) + len(data) > self.settings.workspace_quota_bytes:
            raise QuotaExceeded("This upload would exceed the workspace storage quota.")
        digest = self.store_blob(data)
        fp = self.pipeline_fingerprint
        now = db.utcnow()

        with self.write_lock, self.db.tx() as conn:
            queued = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE workspace_id = ? AND state = 'QUEUED'", (ws,)
            ).fetchone()[0]
            if queued >= self.settings.max_queued_jobs:
                raise QueueFull("The import queue is full. Try again when current imports finish.")
            conn.execute(
                "INSERT OR IGNORE INTO blobs (sha256, bytes, created_at) VALUES (?,?,?)", (digest, len(data), now)
            )
            doc = conn.execute(
                "SELECT * FROM documents WHERE workspace_id = ? AND display_name = ? AND deleted_at IS NULL", (ws, name)
            ).fetchone()
            if doc is not None and not policy.can_view_document(conn, actor, doc["id"]):
                raise policy.Forbidden("A document with this name exists and you do not have access to it.")
            if doc is not None and doc["active_generation_id"]:
                cur = conn.execute(
                    """SELECT r.id, r.blob_sha256, g.fingerprint FROM generations g
                       JOIN revisions r ON r.id = g.revision_id WHERE g.id = ?""",
                    (doc["active_generation_id"],),
                ).fetchone()
                if cur and cur["blob_sha256"] == digest and cur["fingerprint"] == fp:
                    res = Submitted("unchanged", doc["id"], cur["id"], None)
                    self._remember(conn, ws, idempotency_key, res)
                    return res
            if doc is not None:
                running = conn.execute(
                    """SELECT j.id, j.revision_id FROM jobs j JOIN revisions r ON r.id = j.revision_id
                       WHERE j.document_id = ? AND j.state IN ('QUEUED','RUNNING') AND r.blob_sha256 = ?""",
                    (doc["id"], digest),
                ).fetchone()
                if running:
                    res = Submitted("already_queued", doc["id"], running["revision_id"], running["id"])
                    self._remember(conn, ws, idempotency_key, res)
                    return res
                doc_id = doc["id"]
            else:
                doc_id = conn.execute(
                    "INSERT INTO documents (workspace_id, display_name, status, created_by, created_at) VALUES (?,?,?,?,?)",
                    (ws, name, "processing", actor.user_id, now),
                ).lastrowid
                principals = (["workspace"] if shared else []) + (
                    [actor.principal] if actor.user_id is not None else []
                )
                for p in principals:
                    conn.execute(
                        "INSERT INTO document_grants (document_id, principal, granted_by, created_at) VALUES (?,?,?,?)",
                        (doc_id, p, actor.user_id, now),
                    )
            rev = conn.execute(
                "SELECT id FROM revisions WHERE document_id = ? AND blob_sha256 = ?", (doc_id, digest)
            ).fetchone()
            if rev:
                rev_id = rev["id"]
            else:
                rev_id = conn.execute(
                    """INSERT INTO revisions (document_id, blob_sha256, bytes, mime, source_label, created_by, created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (doc_id, digest, len(data), SUPPORTED[ext], clean_display_name(filename), actor.user_id, now),
                ).lastrowid
            job_id = self._enqueue(conn, actor, "ingest", doc_id, rev_id)
            db.audit(
                conn,
                "document.upload",
                workspace_id=ws,
                user_id=actor.user_id,
                target=f"document:{doc_id}",
                detail={"revision": rev_id, "bytes": len(data), "job": job_id},
            )
            res = Submitted("queued", doc_id, rev_id, job_id)
            self._remember(conn, ws, idempotency_key, res)
            return res

    def _remember(self, conn, ws: int, key: str | None, res: Submitted) -> None:
        if key:
            conn.execute(
                "INSERT OR IGNORE INTO idempotency_keys (workspace_id, key, response_json, created_at) VALUES (?,?,?,?)",
                (ws, key.strip()[:120], json.dumps(res.as_dict()), db.utcnow()),
            )

    def _enqueue(self, conn, actor: Actor, kind: str, doc_id: int, rev_id: int | None) -> int:
        now = db.utcnow()
        return conn.execute(
            """INSERT INTO jobs (workspace_id, kind, document_id, revision_id, max_attempts, created_by,
               created_at, updated_at, not_before) VALUES (?,?,?,?,?,?,?,?,?)""",
            (actor.workspace_id, kind, doc_id, rev_id, self.settings.max_attempts, actor.user_id, now, now, now),
        ).lastrowid

    def submit_reindex(self, actor: Actor, document_id: int) -> int:
        """Build a new generation for the active revision (for example after changing the embedder)."""
        policy.require(actor, "editor")
        with self.write_lock, self.db.tx() as conn:
            doc = policy.require_document(conn, actor, document_id)
            rev = (
                doc["active_revision_id"]
                or conn.execute("SELECT MAX(id) FROM revisions WHERE document_id = ?", (document_id,)).fetchone()[0]
            )
            if rev is None:
                raise NotFound("The document has no revision to index.")
            job = self._enqueue(conn, actor, "reindex", document_id, rev)
            db.audit(
                conn,
                "document.reindex",
                workspace_id=actor.workspace_id,
                user_id=actor.user_id,
                target=f"document:{document_id}",
                detail={"job": job},
            )
            return job

    def delete_document(self, actor: Actor, document_id: int) -> int:
        """Hide at once (tombstone + security epoch), then purge derived data in a job."""
        policy.require(actor, "editor")
        with self.write_lock, self.db.tx() as conn:
            policy.require_document(conn, actor, document_id)
            conn.execute(
                "UPDATE documents SET deleted_at = ?, status = 'deleted' WHERE id = ?", (db.utcnow(), document_id)
            )
            conn.execute(
                """UPDATE jobs SET cancel_requested = 1, updated_at = ? WHERE document_id = ?
                   AND state IN ('QUEUED','RUNNING') AND kind != 'purge'""",
                (db.utcnow(), document_id),
            )
            policy.bump_epoch(conn, actor.workspace_id)
            job = self._enqueue(conn, actor, "purge", document_id, None)
            db.audit(
                conn,
                "document.delete",
                workspace_id=actor.workspace_id,
                user_id=actor.user_id,
                target=f"document:{document_id}",
                detail={"purge_job": job},
            )
            return job

    # ---------- documents ----------
    def list_documents(self, actor: Actor) -> list[dict]:
        ids = policy.visible_document_ids(self.conn, actor)
        if not ids:
            return []
        rows = self.conn.execute(
            f"""SELECT d.id, d.display_name, d.status, d.created_at, d.active_revision_id,
                      r.id AS revision_id, r.mime, r.bytes, r.blob_sha256, r.warnings,
                      g.id AS generation_id, g.fingerprint, g.actual_chunks,
                      (SELECT COUNT(*) FROM pages p WHERE p.revision_id = r.id) AS pages,
                      (SELECT COUNT(*) FROM revisions r2 WHERE r2.document_id = d.id) AS revisions,
                      (SELECT j.id FROM jobs j WHERE j.document_id = d.id ORDER BY j.id DESC LIMIT 1) AS last_job_id,
                      (SELECT j.last_error FROM jobs j WHERE j.document_id = d.id ORDER BY j.id DESC LIMIT 1) AS last_error,
                      (SELECT GROUP_CONCAT(principal) FROM document_grants dg WHERE dg.document_id = d.id) AS grants
               FROM documents d
               LEFT JOIN revisions r ON r.id = COALESCE(d.active_revision_id,
                    (SELECT MAX(id) FROM revisions WHERE document_id = d.id))
               LEFT JOIN generations g ON g.id = d.active_generation_id
               WHERE d.id IN ({",".join(str(i) for i in ids)})
               ORDER BY d.display_name COLLATE NOCASE"""
        ).fetchall()
        out = []
        for r in rows:
            grants = (r["grants"] or "").split(",") if r["grants"] else []
            out.append(
                {
                    "id": r["id"],
                    "name": r["display_name"],
                    "status": r["status"],
                    "created_at": r["created_at"],
                    "revision_id": r["revision_id"],
                    "revisions": r["revisions"],
                    "mime": r["mime"],
                    "bytes": r["bytes"],
                    "sha256": r["blob_sha256"],
                    "pages": r["pages"],
                    "chunks": r["actual_chunks"] or 0,
                    "generation_id": r["generation_id"],
                    "fingerprint": r["fingerprint"],
                    "last_job_id": r["last_job_id"],
                    "error": r["last_error"] if r["status"] == "failed" else None,
                    "shared": "workspace" in grants,
                    "warnings": [w for w in (r["warnings"] or "").split("\n") if w],
                }
            )
        return out

    def get_document(self, actor: Actor, document_id: int) -> dict:
        policy.require_document(self.conn, actor, document_id)
        for d in self.list_documents(actor):
            if d["id"] == document_id:
                d["page_list"] = [
                    {
                        "ordinal": p["ordinal"],
                        "label": p["label"],
                        "chars": p["n"],
                        "method": p["method"],
                        "confidence": p["confidence"],
                    }
                    for p in self.conn.execute(
                        """SELECT ordinal, label, LENGTH(text) AS n, method, confidence FROM pages
                           WHERE revision_id = ? ORDER BY ordinal""",
                        (d["revision_id"],),
                    )
                ]
                d["revision_history"] = [
                    {
                        "id": r["id"],
                        "sha256": r["blob_sha256"],
                        "bytes": r["bytes"],
                        "status": r["status"],
                        "created_at": r["created_at"],
                        "active": r["id"] == d["revision_id"] and d["status"] == "active",
                    }
                    for r in self.conn.execute(
                        "SELECT * FROM revisions WHERE document_id = ? ORDER BY id DESC", (document_id,)
                    )
                ]
                return d
        raise NotFound("Document not found.")

    def get_page(self, actor: Actor, revision_id: int, ordinal: int) -> dict:
        """Page text, only for revisions of a document the actor can see right now."""
        row = self.conn.execute(
            """SELECT p.ordinal, p.label, p.text, p.text_sha256, p.method, p.confidence, r.id AS revision_id,
                      r.mime, r.status AS revision_status, d.id AS document_id, d.display_name, d.active_revision_id
               FROM pages p JOIN revisions r ON r.id = p.revision_id
               JOIN documents d ON d.id = r.document_id
               WHERE p.revision_id = ? AND p.ordinal = ? AND r.status != 'PURGED'""",
            (revision_id, ordinal),
        ).fetchone()
        if row is None or not policy.can_view_document(self.conn, actor, row["document_id"]):
            raise NotFound("Page not found.")
        total = self.conn.execute("SELECT COUNT(*) FROM pages WHERE revision_id = ?", (revision_id,)).fetchone()[0]
        return {
            "document_id": row["document_id"],
            "document": row["display_name"],
            "mime": row["mime"],
            "revision_id": row["revision_id"],
            "ordinal": row["ordinal"],
            "label": row["label"],
            "text": row["text"],
            "text_sha256": row["text_sha256"],
            "method": row["method"],
            "confidence": row["confidence"],
            "page_count": total,
            "superseded": row["active_revision_id"] != row["revision_id"],
            "has_image": row["mime"] == "application/pdf",
        }

    def page_blob(self, actor: Actor, revision_id: int, ordinal: int) -> tuple[bytes, dict]:
        page = self.get_page(actor, revision_id, ordinal)
        if page["mime"] != "application/pdf":
            raise NotFound("Only PDF pages have an image.")
        digest = self.conn.execute("SELECT blob_sha256 FROM revisions WHERE id = ?", (revision_id,)).fetchone()[0]
        return self.read_blob(digest), page

    # ---------- jobs ----------
    def list_jobs(self, actor: Actor, limit: int = 50) -> list[dict]:
        visible = set(policy.visible_document_ids(self.conn, actor))
        rows = self.conn.execute(
            """SELECT j.*, d.display_name FROM jobs j LEFT JOIN documents d ON d.id = j.document_id
               WHERE j.workspace_id = ? ORDER BY j.id DESC LIMIT ?""",
            (actor.workspace_id, limit),
        ).fetchall()
        return [
            job_dict(r)
            for r in rows
            if r["kind"] == "purge" and actor.at_least("editor") or r["document_id"] in visible
        ]

    def get_job(self, actor: Actor, job_id: int) -> dict:
        for j in self.list_jobs(actor, limit=10_000):
            if j["id"] == job_id:
                return j
        raise NotFound("Job not found.")

    def cancel_job(self, actor: Actor, job_id: int) -> dict:
        """Queued jobs stop at once; running jobs stop at their next stage boundary."""
        policy.require(actor, "editor")
        job = self.get_job(actor, job_id)
        if job["kind"] == "purge":
            raise policy.Forbidden("Deletion cannot be cancelled once started.")
        with self.write_lock, self.db.tx() as conn:
            now = db.utcnow()
            conn.execute(
                """UPDATE jobs SET state = 'CANCELLED', stage = 'CANCELLED', finished_at = ?, updated_at = ?
                   WHERE id = ? AND state = 'QUEUED'""",
                (now, now, job_id),
            )
            conn.execute(
                "UPDATE jobs SET cancel_requested = 1, updated_at = ? WHERE id = ? AND state = 'RUNNING'", (now, job_id)
            )
            _settle_document_status(conn, job["document_id"])
        return self.get_job(actor, job_id)


def _settle_document_status(conn, document_id: int | None) -> None:
    """A document with no active generation and no pending job is 'failed'."""
    if document_id is None:
        return
    doc = conn.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
    if doc is None or doc["deleted_at"] is not None:
        return
    pending = conn.execute(
        "SELECT 1 FROM jobs WHERE document_id = ? AND state IN ('QUEUED','RUNNING')", (document_id,)
    ).fetchone()
    if doc["active_generation_id"]:
        status = "active"
    elif pending:
        status = "processing"
    else:
        status = "failed"
    conn.execute("UPDATE documents SET status = ? WHERE id = ?", (status, document_id))


def job_dict(r) -> dict:
    return {
        "id": r["id"],
        "kind": r["kind"],
        "document_id": r["document_id"],
        "document": r["display_name"] if "display_name" in r.keys() else None,  # noqa: SIM118 (sqlite3.Row)
        "state": r["state"],
        "stage": r["stage"],
        "progress": round(r["progress"], 3),
        "attempts": r["attempts"],
        "max_attempts": r["max_attempts"],
        "error": r["last_error"],
        "cancel_requested": bool(r["cancel_requested"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "finished_at": r["finished_at"],
        "result": json.loads(r["result_json"]) if r["result_json"] else None,
    }
