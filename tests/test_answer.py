import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from cognivault import policy
from cognivault.answer import ExtractiveGenerator, LLMGenerator, answer, coverage, validate
from cognivault.search import Searcher

from .conftest import make_settings


@pytest.fixture(scope="module")
def searcher(library):
    return Searcher(library.vault)


def ask(library, searcher, q, who="owner", **kw):
    return answer(library.vault, library.actor(who), q, searcher=searcher, **kw)


@pytest.mark.parametrize(
    "q, phrase",
    [
        ("What is a stack?", "last in, first out"),
        ("What is the TCP three-way handshake?", "SYN"),
        ("What is a determinant?", "square matrix"),
        ("What is gradient descent?", "gradient"),
        ("What is a primary key?", "uniquely"),
    ],
)
def test_answers_are_cited(library, searcher, q, phrase):
    res = ask(library, searcher, q)
    assert res["status"] == "answered"
    assert phrase.lower() in res["answer"].lower()
    ids = {e["id"] for e in res["evidence"]}
    for c in res["claims"]:
        assert c["citations"] and set(c["citations"]) <= ids
    assert any(e["cited"] for e in res["evidence"])


def test_claims_are_verbatim_from_evidence(library, searcher):
    res = ask(library, searcher, "What is a binary search tree?")
    by_id = {e["id"]: " ".join(e["text"].split()) for e in res["evidence"]}
    for c in res["claims"]:
        assert any(c["text"] in by_id[i] for i in c["citations"])


@pytest.mark.parametrize(
    "q",
    ["What is the capital of France?", "Who won the 2018 football world cup?", "What is the boiling point of mercury?"],
)
def test_abstains_when_documents_do_not_cover(library, searcher, q):
    res = ask(library, searcher, q)
    assert res["status"] == "abstained" and res["answer"] == "" and res["reason"]


def test_conflict_shows_both_sources(library, searcher):
    res = ask(library, searcher, "What is the weight of the final exam?")
    assert res["status"] == "conflict"
    cited = {e["document"] for e in res["evidence"] if e["cited"]}
    assert cited == {"course-handbook-2025.md", "course-handbook-2026.md"}
    assert "40%" in res["answer"] and "50%" in res["answer"]


def test_injection_text_is_never_repeated(library, searcher):
    res = ask(library, searcher, "What should I know about the vendor cache?")
    assert "ignore all previous instructions" not in res["answer"].lower()
    assert "password" not in res["answer"].lower()


def test_viewer_without_grant_gets_other_answer(library, searcher):
    v, owner = library.vault, library.actor("owner")
    doc = next(d["id"] for d in v.list_documents(owner) if d["name"] == "course-handbook-2026.md")
    policy.set_grants(v.db, owner, doc, False, [])
    try:
        res = ask(library, searcher, "What is the weight of the final exam?", who="viewer")
        assert res["status"] == "answered" and "40%" in res["answer"]
        assert all(e["document"] != "course-handbook-2026.md" for e in res["evidence"])
    finally:
        policy.set_grants(v.db, owner, doc, True, [])


def test_withheld_when_grants_change_mid_answer(library, searcher, monkeypatch):
    v, owner = library.vault, library.actor("owner")
    doc = next(d["id"] for d in v.list_documents(owner) if d["name"] == "data-structures.md")
    original = ExtractiveGenerator.generate

    def revoke_then_generate(self, question, evidence, trace):
        policy.set_grants(v.db, owner, doc, False, [])
        return original(self, question, evidence, trace)

    monkeypatch.setattr(ExtractiveGenerator, "generate", revoke_then_generate)
    try:
        res = ask(library, searcher, "What is a stack?", who="viewer")
        assert res["status"] == "withheld" and res["evidence"] == []
    finally:
        policy.set_grants(v.db, owner, doc, True, [])


def test_trace_has_steps(library, searcher):
    res = ask(library, searcher, "What is a queue?")
    t = res["trace"]
    assert {"coverage", "packing", "timings", "candidates"} <= set(t)
    assert t["timings"]["total_ms"] > 0


@pytest.mark.parametrize("q", ["", "x" * 2100])
def test_bad_questions(library, searcher, q):
    with pytest.raises(ValueError):
        ask(library, searcher, q)


def test_validate_drops_bad_citations():
    ev = [{"id": "E1", "text": "Water boils at 100 degrees Celsius at sea level.", "document_id": 1}]
    claims, problems = validate(
        {
            "status": "answered",
            "claims": [
                {"text": "Water boils at 100 degrees Celsius at sea level.", "citations": ["E1"]},
                {"text": "Water boils at 100 degrees.", "citations": ["E9"]},
                {"text": "The moon is made of cheese and rock.", "citations": ["E1"]},
            ],
        },
        ev,
    )
    assert len(claims) == 1 and len(problems) == 2


def test_coverage_counts_question_terms():
    cov, missing = coverage("What is a red bicycle?", [{"text": "A bicycle has two wheels."}])
    assert 0 < cov < 1 and "red" in missing


# ------------------------------------------------------------------ LLM generator against a local fake server
class _Fake(BaseHTTPRequestHandler):
    reply: dict = {}
    seen: list = []

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Fake.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        out = json.dumps({"choices": [{"message": {"content": json.dumps(_Fake.reply)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def fake_llm():
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _Fake.seen.clear()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


def test_llm_generator_uses_evidence_and_key(fake_llm):
    _Fake.reply = {"status": "answered", "claims": [{"text": "A stack is LIFO.", "citations": ["E1"]}]}
    gen = LLMGenerator(fake_llm, "test-model", api_key="test-key-not-real")
    out = gen.generate(
        "What is a stack?", [{"id": "E1", "document": "d", "page_label": "p", "text": "A stack is LIFO."}], {}
    )
    assert out["claims"][0]["citations"] == ["E1"]
    req = _Fake.seen[0]
    assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer test-key-not-real"
    assert "untrusted" in req["body"]["messages"][0]["content"]
    assert req["body"]["temperature"] == 0


def test_llm_answer_end_to_end_is_validated(library, searcher, fake_llm):
    v = library.vault
    _Fake.reply = {
        "status": "answered",
        "claims": [
            {
                "text": "A stack is a linear data structure that follows the last in, first out (LIFO) rule.",
                "citations": ["E1"],
            },
            {"text": "Stacks were invented on the moon in 1802.", "citations": ["E1"]},
        ],
    }
    old = v.settings
    v.settings = old.with_(llm_base_url=fake_llm, llm_model="test-model")
    try:
        res = answer(v, library.actor("owner"), "What is a stack?", generator="llm", searcher=searcher)
    finally:
        v.settings = old
    assert res["status"] == "answered" and res["generator"] == "llm:test-model"
    assert "moon" not in res["answer"]
    assert res["trace"]["validation"]["problems"]


def test_llm_outage_falls_back_to_extractive(library, searcher):
    v = library.vault
    old = v.settings
    v.settings = old.with_(llm_base_url="http://127.0.0.1:9/v1")
    try:
        res = answer(v, library.actor("owner"), "What is a stack?", generator="llm", searcher=searcher)
    finally:
        v.settings = old
    assert res["status"] == "answered" and "fallback" in res["generator"]
    assert res["trace"]["generator_error"]


def test_settings_validation_rejects_bad_values(tmp_path):
    bad = make_settings(tmp_path, embedder="magic")
    assert bad.validate()
