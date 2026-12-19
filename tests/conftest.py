"""Shared fixtures. Everything runs offline with the built-in hashing embedder."""

from __future__ import annotations

from pathlib import Path

import pytest

from cognivault import auth, policy
from cognivault.config import Settings
from cognivault.jobs import Worker
from cognivault.vault import Vault

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DOCS = ROOT / "sample_data" / "docs"
SAMPLE_CASES = ROOT / "sample_data" / "eval_cases.json"
PASSWORD = "test-password-123"  # test-only value

ENV_VARS = (
    "COGNIVAULT_EMBEDDER",
    "COGNIVAULT_GENERATOR",
    "COGNIVAULT_RERANKER",
    "COGNIVAULT_DATA",
    "COGNIVAULT_ALLOWED_HOSTS",
    "COGNIVAULT_EMBEDDED_WORKER",
    "COGNIVAULT_PARSER_ISOLATION",
    "COGNIVAULT_LLM_API_KEY",
    "COGNIVAULT_MAX_UPLOAD_MB",
    "COGNIVAULT_WORKSPACE_QUOTA_MB",
)


def make_settings(data_dir: Path, **changes) -> Settings:
    base = Settings(
        data_dir=data_dir,
        embedder="hashing",
        generator="extractive",
        reranker="overlap",
        parser_isolation=False,
        embedded_worker=False,
        log_level="WARNING",
    )
    return base.with_(**changes) if changes else base


def run_jobs(vault: Vault) -> int:
    return Worker(vault, name="test").run_until_idle(wait_for_backoff=True)


def ingest(vault: Vault, actor, *paths: Path, wait: bool = True) -> list:
    res = [vault.submit_upload(actor, p.name, p.read_bytes()) for p in paths]
    if wait:
        run_jobs(vault)
    return res


def doc_id(vault: Vault, actor, name: str) -> int:
    return next(d["id"] for d in vault.list_documents(actor) if d["name"] == name)


class Team:
    """A workspace with an owner, an editor and a viewer."""

    def __init__(self, vault: Vault):
        self.vault = vault
        self.users = {
            name: auth.create_user(vault.db, name, PASSWORD, name.title(), is_admin=name == "owner")
            for name in ("owner", "editor", "viewer", "outsider")
        }
        self.ws = policy.create_workspace(vault.db, "Team library", self.users["owner"].id)
        owner = self.actor("owner")
        policy.set_member(vault.db, owner, self.users["editor"].id, "editor")
        policy.set_member(vault.db, owner, self.users["viewer"].id, "viewer")
        self.other_ws = policy.create_workspace(vault.db, "Outsider library", self.users["outsider"].id)

    def actor(self, name: str, ws: int | None = None) -> policy.Actor:
        u = self.users[name]
        return policy.actor_for(self.vault.conn, u.id, u.username, ws or self.ws)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path / "data")


@pytest.fixture
def vault(settings):
    v = Vault(settings)
    yield v
    v.close()


@pytest.fixture
def team(vault):
    return Team(vault)


@pytest.fixture
def owner(team):
    return team.actor("owner")


@pytest.fixture
def system_actor(vault):
    ws = policy.create_workspace(vault.db, "Local", None)
    return policy.Actor.system(ws)


@pytest.fixture(scope="session")
def library(tmp_path_factory):
    """The whole sample library, ingested once. Tests must not change it."""
    v = Vault(make_settings(tmp_path_factory.mktemp("library") / "data"))
    t = Team(v)
    ingest(v, t.actor("owner"), *sorted(SAMPLE_DOCS.iterdir()))
    yield t
    v.close()
