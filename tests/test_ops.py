import io
import json
import zipfile

import pytest

from cognivault import backup, doctor, policy
from cognivault import conversations as cv
from cognivault.search import Searcher
from cognivault.vault import Vault

from .conftest import SAMPLE_DOCS, doc_id, ingest, make_settings


@pytest.fixture
def filled(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "data-structures.md", SAMPLE_DOCS / "machine-learning-basics.pdf")
    c = cv.create(vault.db, owner)
    cv.ask(vault, owner, c["id"], "What is a stack?")
    from cognivault import auth

    auth.login(vault.db, "owner", "test-password-123", auth.LoginThrottle())
    return team


def test_backup_verify_restore_round_trip(vault, filled, tmp_path):
    info = backup.create(vault)
    assert info["counts"]["documents"] == 2
    path = vault.settings.backup_dir / info["name"]
    rep = backup.verify(path)
    assert rep["ok"], rep["problems"]
    import sqlite3

    con = sqlite3.connect(path / "cognivault.db")
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0] == 0
    con.close()
    out = backup.restore(path, tmp_path / "restored", vault.settings)
    assert out["vectors_rebuilt"]["chunks"] > 0
    v2 = Vault(make_settings(tmp_path / "restored"))
    try:
        owner2 = policy.actor_for(v2.conn, filled.users["owner"].id, "owner", filled.ws)
        res = Searcher(v2).search(owner2, "last in first out", mode="dense")
        assert res["results"][0]["document"] == "data-structures.md"
        assert v2.page_blob(
            owner2, v2.get_document(owner2, doc_id(v2, owner2, "machine-learning-basics.pdf"))["revision_id"], 1
        )[0].startswith(b"%PDF")
    finally:
        v2.close()


def test_verify_detects_tampering(vault, filled):
    info = backup.create(vault)
    path = vault.settings.backup_dir / info["name"]
    blob = next((path / "blobs").rglob("*"))
    while blob.is_dir():
        blob = next(blob.iterdir())
    blob.write_bytes(b"tampered")
    rep = backup.verify(path)
    assert not rep["ok"] and any("checksum" in p for p in rep["problems"])
    with pytest.raises(ValueError):
        backup.restore(path, vault.settings.data_dir.parent / "elsewhere")


def test_restore_refuses_non_empty_target(vault, filled, tmp_path):
    path = vault.settings.backup_dir / backup.create(vault)["name"]
    (tmp_path / "busy").mkdir()
    (tmp_path / "busy" / "x").write_text("keep me")
    with pytest.raises(FileExistsError):
        backup.restore(path, tmp_path / "busy")


def test_backups_are_pruned(vault, filled):
    for _ in range(4):
        backup.create(vault, keep=2)
    assert len(backup.list_backups(vault.settings)) == 2


def test_missing_manifest(tmp_path):
    assert backup.verify(tmp_path)["ok"] is False


def test_export_contents_by_role(vault, filled):
    owner = filled.actor("owner")
    z = zipfile.ZipFile(io.BytesIO(__import__("cognivault.export", fromlist=["x"]).export_workspace(vault, owner)))
    names = z.namelist()
    assert {"manifest.json", "documents.json", "graph.json", "study_sets.json", "README.txt"} <= set(names)
    assert any(n.startswith("conversations/") and n.endswith(".md") for n in names)
    assert any(n.startswith("sources/") for n in names)
    assert json.loads(z.read("manifest.json"))["includes_sources"] is True
    from cognivault.export import export_workspace

    viewer = filled.actor("viewer")
    zv = zipfile.ZipFile(io.BytesIO(export_workspace(vault, viewer)))
    assert not any(n.startswith("sources/") for n in zv.namelist())
    assert not any(n.startswith("conversations/") for n in zv.namelist())  # owner's chats are private
    with pytest.raises(policy.Forbidden):
        export_workspace(vault, viewer, include_sources=True)


def test_doctor_healthy_then_repairs(vault, filled):
    rep = doctor.run(vault)
    assert rep["status"] in {"ok", "warning"}
    with vault.db.tx() as c:
        c.execute("DELETE FROM chunk_vectors WHERE rowid IN (SELECT rowid FROM chunk_vectors LIMIT 3)")
    orphan = vault.settings.blob_dir / "ab" / ("ab" + "0" * 62)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan")
    bad = doctor.run(vault)
    failing = {c["check"] for c in bad["checks"] if not c["ok"]}
    assert any("vector" in f for f in failing) and any("orphan" in f for f in failing)
    doctor.run(vault, repair=True)
    again = doctor.run(vault)
    assert not [c for c in again["checks"] if not c["ok"] and c["level"] == "error"]
    assert not orphan.exists()


def test_doctor_reports_failed_jobs(vault, team):
    vault.submit_upload(team.actor("owner"), "empty.md", b"  ")
    from .conftest import run_jobs

    run_jobs(vault)
    rep = doctor.run(vault)
    failed = next(c for c in rep["checks"] if c["check"] == "failed jobs")
    assert failed["detail"].startswith("1 failed")
