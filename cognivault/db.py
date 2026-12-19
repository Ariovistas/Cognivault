"""SQLite is the single source of truth (plan ADR 02).

Lexical search uses FTS5. Vectors are derived data stored next to the chunks
they belong to and can always be rebuilt. The schema is versioned with
``PRAGMA user_version`` and upgraded by ordered migrations.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE sessions (
    token_sha256 TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE workspaces (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    owner_id INTEGER REFERENCES users(id),
    security_epoch INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE memberships (
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner','editor','viewer')),
    PRIMARY KEY (workspace_id, user_id)
);

CREATE TABLE blobs (
    sha256 TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE documents (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    display_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing'
        CHECK (status IN ('processing','active','failed','deleted')),
    active_revision_id INTEGER REFERENCES revisions(id),
    active_generation_id INTEGER REFERENCES generations(id),
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE UNIQUE INDEX idx_documents_live_name
    ON documents(workspace_id, display_name COLLATE NOCASE) WHERE deleted_at IS NULL;

-- principal is 'workspace' (every member) or 'user:<id>'.
CREATE TABLE document_grants (
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    principal TEXT NOT NULL,
    granted_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY (document_id, principal)
);

CREATE TABLE revisions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256),
    bytes INTEGER NOT NULL,
    mime TEXT NOT NULL,
    source_label TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'UPLOADED'
        CHECK (status IN ('UPLOADED','EXTRACTED','FAILED','PURGED')),
    warnings TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    UNIQUE (document_id, blob_sha256)
);

CREATE TABLE pages (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    ordinal INTEGER NOT NULL,
    label TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'text' CHECK (method IN ('text','ocr','empty')),
    confidence REAL,
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    UNIQUE (revision_id, ordinal)
);

CREATE TABLE generations (
    id INTEGER PRIMARY KEY,
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    fingerprint TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('STAGED','ACTIVE','RETIRED','FAILED')),
    job_id INTEGER REFERENCES jobs(id),
    expected_chunks INTEGER NOT NULL DEFAULT 0,
    actual_chunks INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    activated_at TEXT
);

CREATE TABLE chunks (
    id TEXT PRIMARY KEY,
    generation_id INTEGER NOT NULL REFERENCES generations(id),
    page_id INTEGER NOT NULL REFERENCES pages(id),
    ordinal INTEGER NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    tokens INTEGER NOT NULL DEFAULT 0,
    UNIQUE (generation_id, ordinal)
);
CREATE INDEX idx_chunks_generation ON chunks(generation_id);
CREATE INDEX idx_chunks_page ON chunks(page_id);

CREATE TABLE chunk_vectors (
    chunk_id TEXT NOT NULL REFERENCES chunks(id),
    fingerprint TEXT NOT NULL,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL,
    PRIMARY KEY (chunk_id, fingerprint)
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    heading, text, chunk_id UNINDEXED, tokenize = 'porter unicode61'
);

CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    kind TEXT NOT NULL CHECK (kind IN ('ingest','reindex','purge')),
    document_id INTEGER REFERENCES documents(id),
    revision_id INTEGER REFERENCES revisions(id),
    state TEXT NOT NULL DEFAULT 'QUEUED'
        CHECK (state IN ('QUEUED','RUNNING','SUCCEEDED','FAILED','CANCELLED')),
    stage TEXT NOT NULL DEFAULT 'QUEUED',
    progress REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    fence INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_expires_at TEXT,
    not_before TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    result_json TEXT,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX idx_jobs_state ON jobs(state, id);

CREATE TABLE idempotency_keys (
    workspace_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, key)
);

CREATE TABLE conversations (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER REFERENCES users(id),
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE turns (
    id INTEGER PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    question TEXT NOT NULL,
    retrieval_query TEXT NOT NULL,
    status TEXT NOT NULL,
    answer_json TEXT NOT NULL,
    dependencies_json TEXT NOT NULL,
    generator TEXT NOT NULL,
    document_ids TEXT NOT NULL DEFAULT '',
    feedback INTEGER,
    feedback_note TEXT,
    redacted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (conversation_id, seq)
);

CREATE TABLE graph_nodes (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    UNIQUE (workspace_id, key)
);

CREATE TABLE graph_mentions (
    node_id INTEGER NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL REFERENCES chunks(id),
    generation_id INTEGER NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    PRIMARY KEY (node_id, chunk_id, start_offset)
);
CREATE INDEX idx_mentions_chunk ON graph_mentions(chunk_id);
CREATE INDEX idx_mentions_generation ON graph_mentions(generation_id);

CREATE TABLE graph_edges (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    src_id INTEGER NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    dst_id INTEGER NOT NULL REFERENCES graph_nodes(id) ON DELETE CASCADE,
    relation TEXT NOT NULL,
    method TEXT NOT NULL CHECK (method IN ('co-occurrence','user')),
    status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','confirmed','rejected')),
    note TEXT NOT NULL DEFAULT '',
    reviewed_by INTEGER REFERENCES users(id),
    reviewed_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (workspace_id, src_id, dst_id, relation)
);

CREATE TABLE edge_evidence (
    edge_id INTEGER NOT NULL REFERENCES graph_edges(id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL REFERENCES chunks(id),
    generation_id INTEGER NOT NULL,
    PRIMARY KEY (edge_id, chunk_id)
);
CREATE INDEX idx_edge_evidence_generation ON edge_evidence(generation_id);

CREATE TABLE study_sets (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    user_id INTEGER REFERENCES users(id),
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE study_items (
    id INTEGER PRIMARY KEY,
    set_id INTEGER NOT NULL REFERENCES study_sets(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('card','quiz')),
    generated_json TEXT NOT NULL,
    edited_json TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','accepted','rejected')),
    document_id INTEGER NOT NULL REFERENCES documents(id),
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    page INTEGER NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    excerpt TEXT NOT NULL,
    excerpt_sha256 TEXT NOT NULL,
    interval_days INTEGER NOT NULL DEFAULT 0,
    due_on TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE study_attempts (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES study_items(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id),
    correct INTEGER NOT NULL,
    answered_on TEXT NOT NULL,
    interval_days INTEGER NOT NULL,
    due_on TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE eval_runs (
    id INTEGER PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
    created_by INTEGER REFERENCES users(id),
    split TEXT NOT NULL,
    corpus_fingerprint TEXT NOT NULL,
    config_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    cases_json TEXT NOT NULL,
    duration_ms REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE audit_events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    workspace_id INTEGER,
    user_id INTEGER,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);
"""

# Ordered migrations. Each entry upgrades user_version by one.
MIGRATIONS: list[str] = [SCHEMA_V1]
SCHEMA_VERSION = len(MIGRATIONS)


class SchemaTooNew(RuntimeError):
    pass


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def utc_in(seconds: float) -> str:
    return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def utc_today() -> date:
    return datetime.now(UTC).date()


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations in one transaction each. Returns the new version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise SchemaTooNew(f"The database schema is version {version}, newer than this program ({SCHEMA_VERSION}).")
    for target in range(version + 1, SCHEMA_VERSION + 1):
        script = MIGRATIONS[target - 1]
        conn.executescript("BEGIN;\n" + script + f"\nPRAGMA user_version = {target};\nCOMMIT;")
    return SCHEMA_VERSION


def open_connection(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


class Database:
    """One SQLite connection per thread, plus explicit transactions.

    ``isolation_level=None`` means autocommit; ``tx()`` opens ``BEGIN IMMEDIATE``
    so a write transaction takes the write lock up front (single-writer discipline).
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        conn = self.conn
        migrate(conn)

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = open_connection(self.path)
            self._local.conn = conn
            with self._lock:
                self._all.append(conn)
        return conn

    def tx(self) -> _Tx:
        return _Tx(self.conn)

    def close(self) -> None:
        with self._lock:
            for c in self._all:
                try:
                    c.close()
                except sqlite3.ProgrammingError:
                    pass
            self._all.clear()
        self._local = threading.local()


class _Tx:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.nested = False

    def __enter__(self) -> sqlite3.Connection:
        if self.conn.in_transaction:
            self.nested = True  # join the outer transaction
        else:
            self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self.nested:
            return False
        if exc_type is None:
            self.conn.execute("COMMIT")
        else:
            self.conn.execute("ROLLBACK")
        return False


def audit(conn: sqlite3.Connection, action: str, *, workspace_id=None, user_id=None, target="", detail=None) -> None:
    """Sanitized audit trail: ids and counts, never document text or secrets."""
    import json

    conn.execute(
        "INSERT INTO audit_events (ts, workspace_id, user_id, action, target, detail_json) VALUES (?,?,?,?,?,?)",
        (utcnow(), workspace_id, user_id, action, str(target)[:200], json.dumps(detail or {}, sort_keys=True)),
    )
