import json
import logging
import sqlite3

import numpy as np
import pytest

from cognivault import db, ocr, pdfview
from cognivault.chunker import sha256_text
from cognivault.config import Settings
from cognivault.embeddings import (
    EmbedderUnavailable,
    EmbeddingInvalid,
    HashingEmbedder,
    OllamaEmbedder,
    get_embedder,
    validate_vectors,
)
from cognivault.obs import JsonFormatter, Metrics, redact
from cognivault.parsers import Page, parse_bytes

from .conftest import SAMPLE_DOCS, make_settings

PDF = (SAMPLE_DOCS / "machine-learning-basics.pdf").read_bytes()


def test_hashing_embedder_is_deterministic_and_normalised():
    e = HashingEmbedder()
    a = e.embed(["stack of plates", "stack of plates", "queue at the bank"])
    assert a.shape == (3, 1024) and a.dtype == np.float32
    assert np.allclose(np.linalg.norm(a, axis=1), 1.0, atol=1e-5)
    assert np.allclose(a[0], a[1]) and float(a[0] @ a[2]) < 0.9
    assert e.probe()["ok"]


def test_validate_vectors():
    with pytest.raises(EmbeddingInvalid):
        validate_vectors(np.ones((2, 3), dtype=np.float32), 3)
    with pytest.raises(EmbeddingInvalid):
        validate_vectors(np.array([[np.nan, 1.0]], dtype=np.float32), 1)
    with pytest.raises(EmbeddingInvalid):
        validate_vectors(np.ones((1, 4), dtype=np.float32), 1, dim=8)


def test_ollama_unreachable_is_unavailable():
    e = OllamaEmbedder("http://127.0.0.1:9", "test-model", timeout=1)
    with pytest.raises(EmbedderUnavailable):
        e.embed(["x"])
    assert e.probe()["ok"] is False


def test_get_embedder(tmp_path):
    assert isinstance(get_embedder(make_settings(tmp_path)), HashingEmbedder)
    assert isinstance(get_embedder(make_settings(tmp_path, embedder="ollama")), OllamaEmbedder)


def test_redaction():
    out = redact({"password": "x", "nested": {"api_key": "y", "ok": "token=abc123 and Bearer abc.def"}})
    assert out["password"] == "[redacted]" and out["nested"]["api_key"] == "[redacted]"
    assert "abc123" not in out["nested"]["ok"] and "abc.def" not in out["nested"]["ok"]


def test_json_log_lines_are_redacted():
    rec = logging.LogRecord("cognivault", logging.INFO, "x", 1, "login password=hunter2", None, None)
    rec.request_id = "r1"
    line = json.loads(JsonFormatter().format(rec))
    assert line["request_id"] == "r1" and "hunter2" not in line["msg"]


def test_metrics_prometheus():
    m = Metrics()
    m.inc("http_requests_total", route="/x", status=200)
    m.observe("http_request", 12.0)
    m.observe("http_request", 7000)
    text = m.prometheus({"documents": 3})
    assert 'cognivault_http_requests_total{route="/x",status="200"} 1' in text
    assert 'cognivault_http_request_ms_bucket{le="+Inf"} 2' in text
    assert "cognivault_documents 3" in text


def test_render_png_and_bounds():
    png = pdfview.render_png(PDF, 1, scale=1.0)
    assert png.startswith(b"\x89PNG")
    with pytest.raises(IndexError):
        pdfview.render_png(PDF, 99)


def test_highlight_boxes_for_a_span():
    page = parse_bytes("ml.pdf", PDF).pages[0]
    start = page.text.index("Supervised")
    res = pdfview.highlight_boxes(PDF, 1, sha256_text(page.text), start, start + 40)
    assert res["status"] == "ok" and res["boxes"]
    for x0, y0, x1, y1 in res["boxes"]:
        assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert pdfview.highlight_boxes(PDF, 1, "wrong-hash", 0, 5)["status"] == "text_mismatch"
    assert pdfview.highlight_boxes(PDF, 1, sha256_text(page.text), 5, 1)["status"] == "out_of_bounds"
    assert pdfview.highlight_boxes(PDF, 9, "x", 0, 1)["status"] == "page_out_of_range"


def test_ocr_fills_empty_pages_with_injected_runner():
    pages = [Page(1, "page 1", "", method="empty"), Page(2, "page 2", "Real text.")]
    warnings: list[str] = []
    out = ocr.ocr_empty_pages(
        b"%PDF", pages, warnings, render=lambda data, n: b"png", run=lambda png: ("Scanned words.", 0.91)
    )
    assert out[0].text == "Scanned words." and out[0].method == "ocr" and out[0].confidence == pytest.approx(0.91)
    assert out[1].text == "Real text."


def test_migrations_and_too_new(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION  # idempotent
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(db.SchemaTooNew):
        db.migrate(conn)


def test_nested_transactions_roll_back(vault):
    with pytest.raises(RuntimeError), vault.db.tx() as c:
        c.execute("INSERT INTO workspaces (name, created_at) VALUES ('tmp', 'now')")
        with vault.db.tx() as c2:
            c2.execute("INSERT INTO workspaces (name, created_at) VALUES ('tmp2', 'now')")
        raise RuntimeError("boom")
    assert vault.conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 0


def test_audit_has_no_document_text(vault, team):
    vault.submit_upload(team.actor("owner"), "secret.md", b"# Secret\n\nThe launch code is fake-1234.")
    rows = [r[0] for r in vault.conn.execute("SELECT detail_json FROM audit_events")]
    assert rows and not any("fake-1234" in r for r in rows)


@pytest.mark.parametrize(
    "env, value, field, expected",
    [
        ("COGNIVAULT_MAX_UPLOAD_MB", "5", "max_upload_bytes", 5 * 1024 * 1024),
        (
            "COGNIVAULT_ALLOWED_HOSTS",
            "Notes.Example.Test, localhost",
            "allowed_hosts",
            ("notes.example.test", "localhost"),
        ),
        ("COGNIVAULT_EMBEDDED_WORKER", "false", "embedded_worker", False),
        ("COGNIVAULT_EMBEDDER", "OLLAMA", "embedder", "ollama"),
    ],
)
def test_settings_from_env(monkeypatch, env, value, field, expected):
    monkeypatch.setenv(env, value)
    assert getattr(Settings(), field) == expected


def test_settings_validate(tmp_path):
    assert make_settings(tmp_path).validate() == []
    probs = make_settings(tmp_path, generator="oracle", reranker="x", max_upload_bytes=10).validate()
    assert len(probs) == 3
