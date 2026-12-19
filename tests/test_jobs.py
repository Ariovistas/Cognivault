import threading

import pytest

from cognivault import db
from cognivault.embeddings import EmbedderUnavailable
from cognivault.jobs import BackgroundWorker, LeaseLost, Worker, verify_generation

from .conftest import SAMPLE_DOCS, doc_id, ingest, run_jobs

MD = b"# Waves\n\nA wave carries energy without carrying matter.\n\n## Speed\n\nWave speed equals frequency times wavelength."


def _job(vault, job_id):
    return vault.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def test_stages_and_result(vault, owner):
    res = vault.submit_upload(owner, "waves.md", MD)
    run_jobs(vault)
    j = vault.get_job(owner, res.job_id)
    assert j["state"] == "SUCCEEDED" and j["stage"] == "ACTIVE" and j["progress"] == 1.0
    assert j["result"]["chunks"] >= 1 and j["result"]["pages"] == 2
    assert j["attempts"] == 1


def test_transient_failure_retries_then_succeeds(vault, owner):
    calls = {"n": 0}

    def flaky(stage):
        if stage == "EMBEDDING" and calls["n"] == 0:
            calls["n"] += 1
            raise EmbedderUnavailable("model server is restarting")

    vault.fault_hook = flaky
    res = vault.submit_upload(owner, "waves.md", MD)
    run_jobs(vault)
    j = vault.get_job(owner, res.job_id)
    assert j["state"] == "SUCCEEDED" and j["attempts"] == 2
    assert vault.get_document(owner, res.document_id)["status"] == "active"


def test_gives_up_after_max_attempts(vault, owner):
    def always(stage):
        if stage == "EMBEDDING":
            raise OSError("disk hiccup")

    vault.fault_hook = always
    res = vault.submit_upload(owner, "waves.md", MD)
    run_jobs(vault)
    j = vault.get_job(owner, res.job_id)
    assert j["state"] == "FAILED" and j["attempts"] == 3 and "Gave up" in j["error"]
    assert vault.get_document(owner, res.document_id)["status"] == "failed"


def test_failure_after_staging_leaves_no_searchable_rows(vault, owner):
    def boom(stage):
        if stage == "VERIFYING":
            raise RuntimeError("crash after staging")

    vault.fault_hook = boom
    res = vault.submit_upload(owner, "waves.md", MD)
    run_jobs(vault)
    assert vault.get_job(owner, res.job_id)["state"] == "FAILED"
    c = vault.conn
    assert c.execute("SELECT COUNT(*) FROM generations WHERE state = 'STAGED'").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM generations WHERE state = 'ACTIVE'").fetchone()[0] == 0


def test_retry_cleans_up_its_own_staged_generation(vault, owner):
    seen = {"n": 0}

    def once(stage):
        if stage == "VERIFYING" and seen["n"] == 0:
            seen["n"] += 1
            raise RuntimeError("one-off")

    vault.fault_hook = once
    ingest(vault, owner, SAMPLE_DOCS / "databases.md")
    c = vault.conn
    assert c.execute("SELECT COUNT(*) FROM generations WHERE state = 'ACTIVE'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM generations").fetchone()[0] == 1


def test_permanent_failure_is_not_retried(vault, owner):
    res = vault.submit_upload(owner, "empty.md", b"   ")
    run_jobs(vault)
    j = vault.get_job(owner, res.job_id)
    assert j["state"] == "FAILED" and j["attempts"] == 1
    assert "No readable text" in j["error"]


def test_cancel_queued_job(vault, owner):
    res = vault.submit_upload(owner, "waves.md", MD)
    j = vault.cancel_job(owner, res.job_id)
    assert j["state"] == "CANCELLED"
    assert run_jobs(vault) == 0
    assert vault.get_document(owner, res.document_id)["status"] == "failed"


def test_cancel_running_job_stops_at_next_stage(vault, owner):
    res = vault.submit_upload(owner, "waves.md", MD)

    def cancel_mid(stage):
        if stage == "CHUNKING":
            with vault.db.tx() as c:
                c.execute("UPDATE jobs SET cancel_requested = 1 WHERE id = ?", (res.job_id,))

    vault.fault_hook = cancel_mid
    run_jobs(vault)
    assert vault.get_job(owner, res.job_id)["state"] == "CANCELLED"


def test_purge_cannot_be_cancelled(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    job = vault.delete_document(owner, doc_id(vault, owner, "algorithms.md"))
    from cognivault.policy import Forbidden

    with pytest.raises(Forbidden):
        vault.cancel_job(owner, job)


def test_expired_lease_is_reclaimed_with_new_fence(vault, owner):
    res = vault.submit_upload(owner, "waves.md", MD)
    w1, w2 = Worker(vault, "w1"), Worker(vault, "w2")
    first = w1.claim()
    assert first["fence"] == 1
    assert w2.claim() is None  # lease still held
    with vault.db.tx() as c:
        c.execute("UPDATE jobs SET lease_expires_at = '2000-01-01T00:00:00+00:00' WHERE id = ?", (res.job_id,))
    second = w2.claim()
    assert second["id"] == res.job_id and second["fence"] == 2
    # The old owner's writes are now refused.
    with pytest.raises(LeaseLost):
        w1._stage(first, "CHUNKING", 0.3)
    w1._finish(first, "SUCCEEDED")  # ignored: wrong fence
    assert _job(vault, res.job_id)["state"] == "RUNNING"


def test_purge_runs_before_ingest(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    vault.submit_upload(owner, "waves.md", MD)
    vault.delete_document(owner, doc_id(vault, owner, "algorithms.md"))
    assert Worker(vault).claim()["kind"] == "purge"


def test_paused_worker_does_nothing(vault, owner):
    vault.submit_upload(owner, "waves.md", MD)
    vault.paused.set()
    assert Worker(vault).run_once() is False
    vault.paused.clear()
    assert Worker(vault).run_once() is True


def test_verify_generation_detects_missing_vectors(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "databases.md")
    gen = vault.conn.execute("SELECT id FROM generations WHERE state = 'ACTIVE'").fetchone()[0]
    assert verify_generation(vault.conn, gen, vault.embedder.fingerprint) == []
    with vault.db.tx() as c:
        c.execute("DELETE FROM chunk_vectors WHERE rowid IN (SELECT rowid FROM chunk_vectors LIMIT 1)")
    assert verify_generation(vault.conn, gen, vault.embedder.fingerprint)


def test_background_worker_thread(vault, owner):
    bg = BackgroundWorker(vault)
    bg.start()
    try:
        res = vault.submit_upload(owner, "waves.md", MD)
        done = threading.Event()
        for _ in range(100):
            if vault.get_job(owner, res.job_id)["state"] == "SUCCEEDED":
                done.set()
                break
            bg.stop.wait(0.05)
        assert done.is_set()
    finally:
        bg.close()


def test_jobs_listed_newest_first(vault, owner):
    a = vault.submit_upload(owner, "a.md", MD)
    b = vault.submit_upload(owner, "b.md", MD + b"!")
    ids = [j["id"] for j in vault.list_jobs(owner)]
    assert ids.index(b.job_id) < ids.index(a.job_id)


def test_utc_helpers():
    assert db.utc_in(60) > db.utcnow()
