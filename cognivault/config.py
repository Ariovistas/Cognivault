"""Runtime settings, read from environment variables.

Everything works offline with the defaults. A local model server
(for example Ollama) or your own API key is optional.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _env_int(name: str, default: int) -> int:
    raw = _env(name)
    try:
        return int(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{name} must be a whole number, got {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("COGNIVAULT_DATA", ".cognivault")))
    # Embeddings: "hashing" (offline, built in) or "ollama".
    embedder: str = field(default_factory=lambda: _env("COGNIVAULT_EMBEDDER", "hashing").lower())
    ollama_url: str = field(default_factory=lambda: _env("COGNIVAULT_OLLAMA_URL", "http://localhost:11434"))
    ollama_embed_model: str = field(default_factory=lambda: _env("COGNIVAULT_OLLAMA_EMBED_MODEL", "nomic-embed-text"))
    # Answers: "extractive" (offline, built in) or "llm" (any OpenAI-compatible chat API).
    generator: str = field(default_factory=lambda: _env("COGNIVAULT_GENERATOR", "extractive").lower())
    llm_base_url: str = field(default_factory=lambda: _env("COGNIVAULT_LLM_BASE_URL", "http://localhost:11434/v1"))
    llm_model: str = field(default_factory=lambda: _env("COGNIVAULT_LLM_MODEL", "llama3.2:3b"))
    llm_api_key: str = field(default_factory=lambda: _env("COGNIVAULT_LLM_API_KEY"))
    # Reranker: "overlap" (offline, built in) or "none".
    reranker: str = field(default_factory=lambda: _env("COGNIVAULT_RERANKER", "overlap").lower())
    # Intake limits (plan C002: 50 MiB per file, bounded workspace quota).
    max_upload_bytes: int = field(default_factory=lambda: _env_int("COGNIVAULT_MAX_UPLOAD_MB", 50) * 1024 * 1024)
    workspace_quota_bytes: int = field(
        default_factory=lambda: _env_int("COGNIVAULT_WORKSPACE_QUOTA_MB", 2048) * 1024 * 1024
    )
    max_pages: int = 2000
    max_queued_jobs: int = 100
    # Parsers for binary formats (PDF, DOCX) run in a separate process with a time limit.
    parser_isolation: bool = field(default_factory=lambda: _env_bool("COGNIVAULT_PARSER_ISOLATION", True))
    parser_timeout_s: int = 60
    # Chunking and evidence.
    chunk_chars: int = 700
    abstain_coverage: float = 0.5
    evidence_token_budget: int = 1800
    max_evidence: int = 6
    # Jobs.
    lease_seconds: int = 30
    max_attempts: int = 3
    # Sessions.
    session_hours: int = 12
    cookie_secure: bool = field(default_factory=lambda: _env_bool("COGNIVAULT_COOKIE_SECURE", False))
    allowed_hosts: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            h.strip().lower()
            for h in _env("COGNIVAULT_ALLOWED_HOSTS", "127.0.0.1,localhost,[::1],testserver").split(",")
            if h.strip()
        )
    )
    # Backups.
    backup_keep: int = 5
    # Run the ingestion worker inside the web server process.
    embedded_worker: bool = field(default_factory=lambda: _env_bool("COGNIVAULT_EMBEDDED_WORKER", True))
    log_level: str = field(default_factory=lambda: _env("COGNIVAULT_LOG_LEVEL", "INFO").upper())

    @property
    def db_path(self) -> Path:
        return self.data_dir / "cognivault.db"

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def with_(self, **changes) -> Settings:
        return replace(self, **changes)

    def validate(self) -> list[str]:
        """Startup checks (plan C017). Returns human-readable problems."""
        problems = []
        if self.embedder not in {"hashing", "ollama"}:
            problems.append(f"COGNIVAULT_EMBEDDER must be 'hashing' or 'ollama', not {self.embedder!r}")
        if self.generator not in {"extractive", "llm"}:
            problems.append(f"COGNIVAULT_GENERATOR must be 'extractive' or 'llm', not {self.generator!r}")
        if self.reranker not in {"overlap", "none"}:
            problems.append(f"COGNIVAULT_RERANKER must be 'overlap' or 'none', not {self.reranker!r}")
        if not 1024 <= self.max_upload_bytes <= 512 * 1024 * 1024:
            problems.append("COGNIVAULT_MAX_UPLOAD_MB must be between 1 and 512")
        if self.workspace_quota_bytes < self.max_upload_bytes:
            problems.append("COGNIVAULT_WORKSPACE_QUOTA_MB must be at least the upload limit")
        return problems


def get_settings() -> Settings:
    return Settings()
