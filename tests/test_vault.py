import pytest

from cognivault.parsers import UnsupportedFormat
from cognivault.policy import Forbidden, NotFound
from cognivault.vault import QueueFull, QuotaExceeded, TooLarge, Vault

from .conftest import SAMPLE_DOCS, doc_id, ingest, make_settings, run_jobs

MD = b"# Heat\n\nHeat flows from hot to cold.\n\n## Units\n\nEnergy is measured in joules."


def test_upload_queues_then_activates(vault, owner):
    res = vault.submit_upload(owner, "heat.md", MD)
    assert res.status == "queued" and res.job_id
    assert vault.get_document(owner, res.document_id)["status"] == "processing"
    run_jobs(vault)
    d = vault.get_document(owner, res.document_id)
    assert d["status"] == "active" and d["chunks"] >= 1 and d["pages"] == 2


def test_same_bytes_are_unchanged(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    res = vault.submit_upload(owner, "algorithms.md", (SAMPLE_DOCS / "algorithms.md").read_bytes())
    assert res.status == "unchanged" and res.job_id is None


def test_duplicate_while_queued(vault, owner):
    first = vault.submit_upload(owner, "heat.md", MD)
    second = vault.submit_upload(owner, "heat.md", MD)
    assert second.status == "already_queued" and second.job_id == first.job_id


def test_idempotency_key_replays_response(vault, owner):
    a = vault.submit_upload(owner, "heat.md", MD, idempotency_key="key-1")
    b = vault.submit_upload(owner, "other.md", b"# Other\n\nText.", idempotency_key="key-1")
    assert a == b
    assert len(vault.list_documents(owner)) == 1


def test_new_bytes_make_a_new_revision(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    first = vault.get_document(owner, doc_id(vault, owner, "algorithms.md"))
    vault.submit_upload(owner, "algorithms.md", b"# Algorithms\n\nRewritten notes about sorting.")
    run_jobs(vault)
    second = vault.get_document(owner, first["id"])
    assert second["revisions"] == 2
    assert second["generation_id"] != first["generation_id"]
    old_state = vault.conn.execute("SELECT state FROM generations WHERE id = ?", (first["generation_id"],)).fetchone()[
        0
    ]
    assert old_state == "RETIRED"
    live = vault.conn.execute(
        "SELECT COUNT(*) FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id WHERE c.generation_id = ?",
        (first["generation_id"],),
    ).fetchone()[0]
    assert live == 0


def test_blobs_are_content_addressed(vault, owner):
    vault.submit_upload(owner, "a.md", MD)
    vault.submit_upload(owner, "b.md", MD)
    assert vault.conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 1
    digest = vault.conn.execute("SELECT blob_sha256 FROM revisions LIMIT 1").fetchone()[0]
    assert vault.read_blob(digest) == MD


def test_display_name_and_extension(vault, owner):
    res = vault.submit_upload(owner, "x.md", MD, display_name="../Heat notes")
    assert vault.get_document(owner, res.document_id)["name"] == "Heat notes.md"


def test_too_large(tmp_path, team):
    v = Vault(make_settings(tmp_path / "d2", max_upload_bytes=2048, workspace_quota_bytes=4096))
    from cognivault import auth, policy

    u = auth.create_user(v.db, "big", "test-password-123")
    ws = policy.create_workspace(v.db, "W", u.id)
    actor = policy.actor_for(v.conn, u.id, "big", ws)
    with pytest.raises(TooLarge):
        v.submit_upload(actor, "a.txt", b"x" * 3000)
    v.submit_upload(actor, "a.txt", b"a" * 2000)
    v.submit_upload(actor, "b.txt", b"b" * 2000)
    with pytest.raises(QuotaExceeded):
        v.submit_upload(actor, "c.txt", b"c" * 2000)
    v.close()


def test_queue_limit(tmp_path):
    from cognivault import policy

    v = Vault(make_settings(tmp_path / "d3", max_queued_jobs=2))
    ws = policy.create_workspace(v.db, "W", None)
    a = policy.Actor.system(ws)
    v.submit_upload(a, "1.txt", b"one")
    v.submit_upload(a, "2.txt", b"two")
    with pytest.raises(QueueFull):
        v.submit_upload(a, "3.txt", b"three")
    v.close()


@pytest.mark.parametrize("name, data", [("a.exe", b"MZ"), ("a.pdf", b"not a pdf"), ("a.txt", b"\x00\x01")])
def test_rejected_at_intake(vault, owner, name, data):
    with pytest.raises(UnsupportedFormat):
        vault.submit_upload(owner, name, data)
    assert vault.list_documents(owner) == []


def test_viewer_cannot_overwrite_hidden_doc_name(vault, team):
    owner = team.actor("owner")
    vault.submit_upload(owner, "secret.md", MD, shared=False)
    with pytest.raises(Forbidden):
        vault.submit_upload(team.actor("editor"), "secret.md", b"# Other\n\nOverwrite attempt.")


def test_delete_hides_at_once_and_purges(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    d = doc_id(vault, owner, "algorithms.md")
    job = vault.delete_document(owner, d)
    assert job
    with pytest.raises(NotFound):
        vault.get_document(owner, d)
    run_jobs(vault)
    c = vault.conn
    assert c.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM chunk_vectors").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM pages WHERE text != ''").fetchone()[0] == 0
    assert c.execute("SELECT status FROM revisions").fetchone()[0] == "PURGED"
    assert vault.get_job(owner, job)["state"] == "SUCCEEDED"


def test_reindex_builds_new_generation(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "databases.md")
    d = doc_id(vault, owner, "databases.md")
    before = vault.get_document(owner, d)["generation_id"]
    vault.submit_reindex(owner, d)
    run_jobs(vault)
    assert vault.get_document(owner, d)["generation_id"] != before


def test_pages_and_document_detail(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "machine-learning-basics.pdf")
    d = vault.get_document(owner, doc_id(vault, owner, "machine-learning-basics.pdf"))
    page = vault.get_page(owner, d["revision_id"], 2)
    assert page["has_image"] and page["page_count"] == 3 and page["text"]
    data, _ = vault.page_blob(owner, d["revision_id"], 1)
    assert data.startswith(b"%PDF")
    with pytest.raises(NotFound):
        vault.get_page(owner, d["revision_id"], 99)


def test_page_blob_only_for_pdf(vault, owner):
    ingest(vault, owner, SAMPLE_DOCS / "algorithms.md")
    d = vault.get_document(owner, doc_id(vault, owner, "algorithms.md"))
    with pytest.raises(NotFound):
        vault.page_blob(owner, d["revision_id"], 1)


def test_list_documents_reports_counts(library):
    docs = library.vault.list_documents(library.actor("owner"))
    assert len(docs) == 14
    assert all(d["status"] == "active" for d in docs)
    assert sum(d["chunks"] for d in docs) > 40
    assert {d["mime"] for d in docs} >= {
        "application/pdf",
        "text/markdown",
        "text/html",
        "text/plain",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
