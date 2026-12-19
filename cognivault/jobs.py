"""Durable ingestion jobs (plan C005).

A job moves through stages, and every stage writes its progress through a
*fenced* update: the worker holds a lease (owner + expiry) and a fence token.
When a lease expires, another worker may reclaim the job; it gets a new fence
token, so the old worker's late writes are rejected (``LeaseLost``) and can
never activate stale data.

Stages::

    QUEUED -> EXTRACTING -> CHUNKING -> EMBEDDING -> STAGED -> VERIFYING -> ACTIVE

The new generation is written as STAGED and only becomes ACTIVE in one
transaction that also retires the old generation (compare-and-swap on the
document's active generation). Search therefore sees either the old index or
the new one, never half of each.

Transient failures retry with jittered backoff; a file the parser cannot
read fails at once with a plain-language reason. ``purge`` jobs remove all
derived data of a deleted document.
"""

from __future__ import annotations

import json
import logging
import os
import random
import socket
import threading
import time

import numpy as np

from . import db, graph
from .chunker import chunk_id, chunk_page, sha256_text
from .embeddings import EmbedderUnavailable, validate_vectors
from .ocr import ocr_empty_pages
from .parsers import ParserTimeout, UnsupportedFormat, parse_isolated
from .vault import Vault, _settle_document_status

log = logging.getLogger("cognivault.jobs")

STAGES = ("QUEUED", "EXTRACTING", "CHUNKING", "EMBEDDING", "STAGED", "VERIFYING", "ACTIVE")


class LeaseLost(RuntimeError):
    """Another worker owns this job now; stop without writing anything."""


class Cancelled(RuntimeError):
    pass


class Permanent(RuntimeError):
    """Retrying will not help (bad file, missing revision)."""


def _backoff(attempt: int) -> float:
    return min(60.0, 2.0**attempt) * (0.5 + random.random() / 2)


class Worker:
    def __init__(self, vault: Vault, name: str | None = None):
        self.vault = vault
        self.settings = vault.settings
        self.name = name or f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident() % 10_000}"

    # ------------------------------------------------------------ claiming
    def claim(self) -> dict | None:
        now = db.utcnow()
        with self.vault.write_lock, self.vault.db.tx() as conn:
            row = conn.execute(
                """SELECT * FROM jobs WHERE
                     (state = 'QUEUED' AND (not_before IS NULL OR not_before <= ?))
                     OR (state = 'RUNNING' AND lease_expires_at < ?)
                   ORDER BY CASE kind WHEN 'purge' THEN 0 ELSE 1 END, id LIMIT 1""",
                (now, now),
            ).fetchone()
            if row is None:
                return None
            fence = row["fence"] + 1
            conn.execute(
                """UPDATE jobs SET state = 'RUNNING', fence = ?, attempts = attempts + 1, lease_owner = ?,
                   lease_expires_at = ?, updated_at = ? WHERE id = ?""",
                (fence, self.name, db.utc_in(self.settings.lease_seconds), now, row["id"]),
            )
            job = dict(row)
            job.update(fence=fence, attempts=row["attempts"] + 1, state="RUNNING")
            return job

    def _stage(self, job: dict, stage: str, progress: float, conn=None) -> None:
        """Fenced progress write. Also renews the lease and honours cancellation."""
        if self.vault.fault_hook:
            self.vault.fault_hook(stage)

        def write(c):
            row = c.execute("SELECT fence, cancel_requested, state FROM jobs WHERE id = ?", (job["id"],)).fetchone()
            if row is None or row["fence"] != job["fence"] or row["state"] != "RUNNING":
                raise LeaseLost(f"job {job['id']} was taken over")
            if row["cancel_requested"] and job["kind"] != "purge":
                raise Cancelled("cancelled by a user")
            c.execute(
                """UPDATE jobs SET stage = ?, progress = ?, lease_expires_at = ?, updated_at = ?
                   WHERE id = ? AND fence = ?""",
                (stage, progress, db.utc_in(self.settings.lease_seconds), db.utcnow(), job["id"], job["fence"]),
            )

        if conn is not None:
            write(conn)
        else:
            with self.vault.write_lock, self.vault.db.tx() as c:
                write(c)

    def _finish(
        self, job: dict, state: str, error: str | None = None, result: dict | None = None, retry: bool = False
    ) -> None:
        with self.vault.write_lock, self.vault.db.tx() as conn:
            row = conn.execute("SELECT fence FROM jobs WHERE id = ?", (job["id"],)).fetchone()
            if row is None or row["fence"] != job["fence"]:
                return  # someone else owns it now
            now = db.utcnow()
            if retry:
                conn.execute(
                    """UPDATE jobs SET state = 'QUEUED', stage = 'QUEUED', lease_owner = NULL, lease_expires_at = NULL,
                       not_before = ?, last_error = ?, updated_at = ? WHERE id = ?""",
                    (db.utc_in(_backoff(job["attempts"])), error, now, job["id"]),
                )
            else:
                conn.execute(
                    """UPDATE jobs SET state = ?, stage = ?, progress = ?, lease_owner = NULL, lease_expires_at = NULL,
                       last_error = ?, result_json = ?, finished_at = ?, updated_at = ? WHERE id = ?""",
                    (
                        state,
                        "ACTIVE" if state == "SUCCEEDED" and job["kind"] != "purge" else state,
                        1.0 if state == "SUCCEEDED" else job.get("progress", 0),
                        error,
                        json.dumps(result) if result else None,
                        now,
                        now,
                        job["id"],
                    ),
                )
                if state == "FAILED" and job["revision_id"] and job["kind"] == "ingest":
                    conn.execute(
                        "UPDATE revisions SET status = 'FAILED' WHERE id = ? AND status = 'UPLOADED'",
                        (job["revision_id"],),
                    )
                if state in {"FAILED", "CANCELLED"}:
                    conn.execute(
                        "UPDATE generations SET state = 'FAILED' WHERE job_id = ? AND state = 'STAGED'", (job["id"],)
                    )
            _settle_document_status(conn, job["document_id"])
            db.audit(
                conn,
                f"job.{state.lower() if not retry else 'retry'}",
                workspace_id=job["workspace_id"],
                user_id=job["created_by"],
                target=f"job:{job['id']}",
                detail={"error": error} if error else None,
            )

    # ------------------------------------------------------------ running
    def run_once(self) -> bool:
        """Claim and run one job. Returns False when nothing was ready."""
        if self.vault.paused.is_set():
            return False
        job = self.claim()
        if job is None:
            return False
        started = time.perf_counter()
        try:
            if job["kind"] == "purge":
                result = self._purge(job)
            else:
                result = self._ingest(job)
            result["seconds"] = round(time.perf_counter() - started, 3)
            self._finish(job, "SUCCEEDED", result=result)
            log.info("job succeeded", extra={"job": job["id"], "kind": job["kind"]})
        except LeaseLost:
            log.warning("job lease lost", extra={"job": job["id"]})
        except Cancelled:
            self._finish(job, "CANCELLED", error="Cancelled before it finished.")
        except (UnsupportedFormat, Permanent) as exc:
            self._finish(job, "FAILED", error=str(exc))
        except (ParserTimeout, EmbedderUnavailable, OSError, RuntimeError, ValueError) as exc:
            msg = str(exc) or type(exc).__name__
            if job["attempts"] < job["max_attempts"]:
                self._finish(job, "QUEUED", error=msg, retry=True)
            else:
                self._finish(job, "FAILED", error=f"Gave up after {job['attempts']} attempts: {msg}")
        return True

    def run_until_idle(self, max_jobs: int = 1000, wait_for_backoff: bool = False) -> int:
        """Run jobs until none are ready (tests, CLI). Optionally waits out retry backoff."""
        done = 0
        while done < max_jobs:
            if self.run_once():
                done += 1
                continue
            if wait_for_backoff:
                row = self.vault.conn.execute("SELECT MIN(not_before) FROM jobs WHERE state = 'QUEUED'").fetchone()
                if row[0]:
                    time.sleep(0.05)
                    with self.vault.write_lock, self.vault.db.tx() as conn:
                        conn.execute("UPDATE jobs SET not_before = ? WHERE state = 'QUEUED'", (db.utcnow(),))
                    continue
            break
        return done

    def run_forever(self, stop: threading.Event, idle_sleep: float = 0.5) -> None:
        while not stop.is_set():
            try:
                worked = self.run_once()
            except Exception:  # never let the worker thread die
                log.exception("worker loop error")
                worked = False
            if not worked:
                stop.wait(idle_sleep)

    # ------------------------------------------------------------ ingest
    def _ingest(self, job: dict) -> dict:
        v, s = self.vault, self.settings
        conn = v.conn
        rev = conn.execute("SELECT * FROM revisions WHERE id = ?", (job["revision_id"],)).fetchone()
        doc = conn.execute("SELECT * FROM documents WHERE id = ?", (job["document_id"],)).fetchone()
        if rev is None or doc is None or rev["status"] == "PURGED":
            raise Permanent("The file for this job no longer exists.")
        if doc["deleted_at"]:
            raise Cancelled("document deleted")

        # EXTRACTING: parse in a separate process; OCR image-only PDF pages if Tesseract is available.
        self._stage(job, "EXTRACTING", 0.05)
        have_pages = conn.execute("SELECT COUNT(*) FROM pages WHERE revision_id = ?", (rev["id"],)).fetchone()[0]
        warnings: list[str] = [w for w in (rev["warnings"] or "").split("\n") if w]
        if not have_pages:
            data = v.read_blob(rev["blob_sha256"])
            parsed = parse_isolated(
                rev["source_label"],
                data,
                timeout_s=s.parser_timeout_s,
                max_pages=s.max_pages,
                isolate=s.parser_isolation,
            )
            warnings = list(parsed.warnings)
            pages = parsed.pages
            if rev["mime"] == "application/pdf":
                pages = ocr_empty_pages(data, pages, warnings)
            if not any(p.text for p in pages):
                raise UnsupportedFormat(
                    "No readable text was found in this file. If it is a scan, install "
                    "Tesseract so Cognivault can read it with OCR."
                )
            with v.write_lock, v.db.tx() as c:
                self._stage(job, "EXTRACTING", 0.25, conn=c)
                for p in pages:
                    c.execute(
                        """INSERT OR IGNORE INTO pages (revision_id, ordinal, label, method, confidence, text, text_sha256)
                           VALUES (?,?,?,?,?,?,?)""",
                        (rev["id"], p.ordinal, p.label, p.method, p.confidence, p.text, sha256_text(p.text)),
                    )
                c.execute(
                    "UPDATE revisions SET status = 'EXTRACTED', warnings = ? WHERE id = ?",
                    ("\n".join(warnings), rev["id"]),
                )

        # CHUNKING
        self._stage(job, "CHUNKING", 0.35)
        page_rows = conn.execute(
            "SELECT id, ordinal, text FROM pages WHERE revision_id = ? ORDER BY ordinal", (rev["id"],)
        ).fetchall()
        planned = []
        for p in page_rows:
            for span in chunk_page(p["text"], s.chunk_chars):
                planned.append((p["id"], p["ordinal"], span))
        if not planned:
            raise UnsupportedFormat("The file has no text to index.")

        # EMBEDDING (batched; a model server outage retries later)
        self._stage(job, "EMBEDDING", 0.45)
        texts = [(f"{sp.heading}\n" if sp.heading else "") + sp.text for _, _, sp in planned]
        vectors = []
        for i in range(0, len(texts), 64):
            vectors.append(v.embedder.embed(texts[i : i + 64]))
            self._stage(job, "EMBEDDING", 0.45 + 0.35 * min(1.0, (i + 64) / len(texts)))
        mat = validate_vectors(np.vstack(vectors), len(texts))
        fp = v.embedder.fingerprint

        # STAGED: one transaction writes the generation, chunks, FTS rows, vectors and graph mentions.
        with v.write_lock, v.db.tx() as c:
            self._stage(job, "STAGED", 0.85, conn=c)
            for old in c.execute(
                "SELECT id FROM generations WHERE job_id = ? AND state = 'STAGED'", (job["id"],)
            ).fetchall():
                _drop_generation_rows(c, old[0], keep_row=False)
            gen = c.execute(
                """INSERT INTO generations (revision_id, fingerprint, state, job_id, expected_chunks, created_at)
                   VALUES (?,?, 'STAGED', ?,?,?)""",
                (rev["id"], v.pipeline_fingerprint, job["id"], len(planned), db.utcnow()),
            ).lastrowid
            for n, ((page_id, ordinal, sp), vec) in enumerate(zip(planned, mat)):
                h = sha256_text(sp.text)
                cid = chunk_id(gen, ordinal, sp.start, sp.end, h)
                c.execute(
                    """INSERT INTO chunks (id, generation_id, page_id, ordinal, start_offset, end_offset, heading, text,
                       text_sha256, tokens) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (cid, gen, page_id, n, sp.start, sp.end, sp.heading, sp.text, h, sp.tokens),
                )
                c.execute("INSERT INTO chunks_fts (heading, text, chunk_id) VALUES (?,?,?)", (sp.heading, sp.text, cid))
                c.execute(
                    "INSERT INTO chunk_vectors (chunk_id, fingerprint, dim, vec) VALUES (?,?,?,?)",
                    (cid, fp, mat.shape[1], vec.astype(np.float32).tobytes()),
                )
            c.execute("UPDATE generations SET actual_chunks = ? WHERE id = ?", (len(planned), gen))
            graph_stats = graph.index_generation(c, doc["workspace_id"], gen)

        # VERIFYING: counts, dimensions, a sampled hash and a lexical probe must all agree.
        self._stage(job, "VERIFYING", 0.92)
        problems = verify_generation(conn, gen, fp)
        if problems:
            raise RuntimeError("Verification failed: " + "; ".join(problems))

        # ACTIVE: compare-and-swap the document's active generation, retire the old one.
        with v.write_lock, v.db.tx() as c:
            self._stage(job, "ACTIVE", 0.98, conn=c)
            current = c.execute(
                "SELECT active_generation_id, deleted_at FROM documents WHERE id = ?", (doc["id"],)
            ).fetchone()
            if current["deleted_at"]:
                raise Cancelled("document deleted")
            if current["active_generation_id"] != doc["active_generation_id"]:
                newer = c.execute(
                    "SELECT revision_id FROM generations WHERE id = ?", (current["active_generation_id"],)
                ).fetchone()
                if newer and newer[0] > rev["id"]:
                    raise Permanent("A newer revision was activated while this one was processing.")
            old = current["active_generation_id"]
            c.execute("UPDATE generations SET state = 'ACTIVE', activated_at = ? WHERE id = ?", (db.utcnow(), gen))
            c.execute(
                "UPDATE documents SET active_generation_id = ?, active_revision_id = ?, status = 'active' WHERE id = ?",
                (gen, rev["id"], doc["id"]),
            )
            if old and old != gen:
                _drop_generation_rows(c, old, keep_row=True)
            db.audit(
                c,
                "generation.activate",
                workspace_id=doc["workspace_id"],
                target=f"document:{doc['id']}",
                detail={"generation": gen, "retired": old},
            )
        return {
            "generation_id": gen,
            "pages": len(page_rows),
            "chunks": len(planned),
            "warnings": warnings,
            "graph": graph_stats,
            "fingerprint": fp,
        }

    # ------------------------------------------------------------ purge
    def _purge(self, job: dict) -> dict:
        v = self.vault
        with v.write_lock, v.db.tx() as c:
            self._stage(job, "PURGING", 0.2, conn=c)
            doc_id = job["document_id"]
            gens = [
                r[0]
                for r in c.execute(
                    "SELECT g.id FROM generations g JOIN revisions r ON r.id = g.revision_id WHERE r.document_id = ?",
                    (doc_id,),
                )
            ]
            for g in gens:
                _drop_generation_rows(c, g, keep_row=True)
            chunk_ids = "SELECT c.id FROM chunks c JOIN generations g ON g.id = c.generation_id JOIN revisions r ON r.id = g.revision_id WHERE r.document_id = ?"
            c.execute(f"DELETE FROM graph_mentions WHERE chunk_id IN ({chunk_ids})", (doc_id,))
            c.execute(f"DELETE FROM edge_evidence WHERE chunk_id IN ({chunk_ids})", (doc_id,))
            c.execute(f"DELETE FROM chunks WHERE id IN ({chunk_ids})", (doc_id,))
            c.execute("UPDATE generations SET state = 'RETIRED' WHERE id IN (%s)" % (",".join(map(str, gens)) or "0"))
            c.execute(
                "UPDATE pages SET text = '', text_sha256 = '' WHERE revision_id IN (SELECT id FROM revisions WHERE document_id = ?)",
                (doc_id,),
            )
            c.execute("UPDATE revisions SET status = 'PURGED' WHERE document_id = ?", (doc_id,))
            items = c.execute("DELETE FROM study_items WHERE document_id = ?", (doc_id,)).rowcount
            turns = 0
            for t in c.execute("SELECT id, dependencies_json FROM turns WHERE redacted = 0").fetchall():
                deps = json.loads(t["dependencies_json"] or "{}")
                if doc_id in deps.get("documents", []):
                    c.execute(
                        """UPDATE turns SET redacted = 1, answer_json = '{}', question = '[removed]',
                                 retrieval_query = '' WHERE id = ?""",
                        (t["id"],),
                    )
                    turns += 1
            c.execute(
                """DELETE FROM graph_edges WHERE method = 'co-occurrence'
                   AND NOT EXISTS (SELECT 1 FROM edge_evidence ev WHERE ev.edge_id = graph_edges.id)"""
            )
            c.execute("UPDATE documents SET active_generation_id = NULL WHERE id = ?", (doc_id,))
            db.audit(
                c,
                "document.purge",
                workspace_id=job["workspace_id"],
                target=f"document:{doc_id}",
                detail={"generations": len(gens), "study_items": items, "turns_redacted": turns},
            )
        return {"generations": len(gens), "study_items_removed": items, "turns_redacted": turns}


def _drop_generation_rows(conn, generation_id: int, keep_row: bool) -> None:
    """Remove searchable rows of a generation. Chunks stay for old citations unless the doc is purged."""
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE generation_id = ?", (generation_id,))]
    for i in range(0, len(ids), 500):
        part = ids[i : i + 500]
        marks = ",".join("?" * len(part))
        conn.execute(f"DELETE FROM chunks_fts WHERE chunk_id IN ({marks})", part)
        conn.execute(f"DELETE FROM chunk_vectors WHERE chunk_id IN ({marks})", part)
    graph.drop_generation(conn, generation_id)
    if keep_row:
        conn.execute("UPDATE generations SET state = 'RETIRED' WHERE id = ? AND state = 'ACTIVE'", (generation_id,))
    else:
        conn.execute("DELETE FROM chunks WHERE generation_id = ?", (generation_id,))
        conn.execute("DELETE FROM generations WHERE id = ?", (generation_id,))


def verify_generation(conn, generation_id: int, fingerprint: str) -> list[str]:
    problems = []
    g = conn.execute("SELECT * FROM generations WHERE id = ?", (generation_id,)).fetchone()
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE generation_id = ?", (generation_id,)).fetchone()[0]
    if n_chunks != g["expected_chunks"]:
        problems.append(f"expected {g['expected_chunks']} chunks, found {n_chunks}")
    rows = conn.execute(
        """SELECT v.dim, LENGTH(v.vec) AS n FROM chunk_vectors v JOIN chunks c ON c.id = v.chunk_id
           WHERE c.generation_id = ? AND v.fingerprint = ?""",
        (generation_id, fingerprint),
    ).fetchall()
    if len(rows) != n_chunks:
        problems.append(f"{len(rows)} vectors for {n_chunks} chunks")
    if any(r["n"] != r["dim"] * 4 for r in rows) or len({r["dim"] for r in rows}) > 1:
        problems.append("vector dimensions disagree")
    fts = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE chunk_id IN (SELECT id FROM chunks WHERE generation_id = ?)",
        (generation_id,),
    ).fetchone()[0]
    if fts != n_chunks:
        problems.append(f"{fts} lexical rows for {n_chunks} chunks")
    sample = conn.execute(
        "SELECT c.text, c.text_sha256, c.start_offset, c.end_offset, p.text AS page FROM chunks c "
        "JOIN pages p ON p.id = c.page_id WHERE c.generation_id = ? ORDER BY RANDOM() LIMIT 5",
        (generation_id,),
    ).fetchall()
    for s in sample:
        if sha256_text(s["text"]) != s["text_sha256"] or s["page"][s["start_offset"] : s["end_offset"]] != s["text"]:
            problems.append("a chunk does not match its page offsets")
            break
    return problems


class BackgroundWorker:
    """Runs a Worker in a daemon thread (used by ``cognivault serve``)."""

    def __init__(self, vault: Vault):
        self.worker = Worker(vault, name=f"embedded:{os.getpid()}")
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self.worker.run_forever, args=(self.stop,), daemon=True, name="cognivault-worker"
        )

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        self.thread.join(5)
