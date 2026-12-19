import pytest

from cognivault import policy, rerank
from cognivault.packing import pack
from cognivault.search import Searcher, fts_query


@pytest.fixture(scope="module")
def searcher(library):
    return Searcher(library.vault)


def top_doc(res):
    return res["results"][0]["document"]


@pytest.mark.parametrize("mode", ["lexical", "dense", "hybrid"])
@pytest.mark.parametrize(
    "query, doc",
    [
        ("three-way handshake SYN ACK", "computer-networks.md"),
        ("last in first out stack", "data-structures.md"),
        ("primary key foreign key", "databases.md"),
        ("determinant of a square matrix", "linear-algebra.md"),
        ("deadlock conditions", "operating-systems.md"),
    ],
)
def test_modes_find_the_right_document(library, searcher, mode, query, doc):
    res = searcher.search(library.actor("owner"), query, mode=mode, k=5)
    assert doc in [h["document"] for h in res["results"][:3]]


def test_hits_carry_exact_locators(library, searcher):
    v = library.vault
    res = searcher.search(library.actor("owner"), "gradient descent", k=3)
    for h in res["results"]:
        page = v.conn.execute(
            "SELECT text FROM pages WHERE revision_id = ? AND ordinal = ?", (h["revision_id"], h["page"])
        ).fetchone()[0]
        assert page[h["start"] : h["end"]] == h["text"]
        assert set(h["lanes"]) <= {"lexical", "dense", "graph"}


def test_pdf_hits_have_page_labels(library, searcher):
    res = searcher.search(library.actor("owner"), "gradient descent learning rate", k=5)
    pdf = [h for h in res["results"] if h["mime"] == "application/pdf"]
    assert pdf and pdf[0]["page_label"].startswith("page ")


def test_explain_trace(library, searcher):
    res = searcher.search(library.actor("owner"), "binary search tree", explain=True)
    assert "trace" in res and res["timings"]["total_ms"] >= 0
    assert res["reranked"] is True


def test_document_and_mime_filters(library, searcher):
    owner = library.actor("owner")
    docs = {d["name"]: d["id"] for d in library.vault.list_documents(owner)}
    res = searcher.search(owner, "matrix", document_ids=[docs["databases.md"]])
    assert {h["document"] for h in res["results"]} <= {"databases.md"}
    res = searcher.search(owner, "gradient", mimes=["application/pdf"])
    assert {h["mime"] for h in res["results"]} == {"application/pdf"}


def test_restricted_document_never_returned(library, searcher):
    v, owner = library.vault, library.actor("owner")
    doc = next(d["id"] for d in v.list_documents(owner) if d["name"] == "security-basics.md")
    policy.set_grants(v.db, owner, doc, False, [])
    try:
        for mode in ("lexical", "dense", "hybrid"):
            res = searcher.search(library.actor("viewer"), "password hashing salt", mode=mode, k=20)
            assert "security-basics.md" not in {h["document"] for h in res["results"]}
        res = searcher.search(owner, "password hashing salt", k=5)
        assert "security-basics.md" in {h["document"] for h in res["results"]}
    finally:
        policy.set_grants(v.db, owner, doc, True, [])


def test_outsider_sees_nothing(library, searcher):
    outsider = library.actor("outsider", library.other_ws)
    assert searcher.search(outsider, "stack queue")["results"] == []


def test_graph_lane_adds_candidates(library, searcher):
    res = searcher.search(library.actor("owner"), "TCP", use_graph=True, k=10)
    assert res["graph"] is True
    assert res["results"]


@pytest.mark.parametrize("q", ["", "   ", "x" * 3000])
def test_bad_queries_rejected(library, searcher, q):
    with pytest.raises(ValueError):
        searcher.search(library.actor("owner"), q)


def test_bad_mode_rejected(library, searcher):
    with pytest.raises(ValueError):
        searcher.search(library.actor("owner"), "stack", mode="fuzzy")


def test_punctuation_only_query_returns_list(library, searcher):
    assert isinstance(searcher.search(library.actor("owner"), "?!")["results"], list)


def test_fts_query_escapes_operators():
    expr, terms = fts_query('stack NOT "queue" OR (x*)')
    assert expr is not None and "NOT" not in expr.replace('"NOT"', "")
    assert terms


def test_rerank_prefers_full_coverage():
    a = rerank.score("binary search tree", "A binary search tree keeps keys ordered.", "")
    b = rerank.score("binary search tree", "Trees are used for search, sometimes binary.", "")
    assert a["score"] > b["score"] and a["bigrams"] == 1.0
    assert rerank.score("the of", "anything")["score"] == 0.0


def test_rerank_keeps_tail_order():
    hits = [
        {"chunk_id": f"c{i}", "score": 1.0 - i / 100, "text": "alpha" if i else "beta gamma", "heading": ""}
        for i in range(5)
    ]
    out = rerank.rerank("beta gamma", hits, depth=3)
    assert out[0]["chunk_id"] == "c0"
    assert [h["chunk_id"] for h in out[3:]] == ["c3", "c4"]


def _hit(cid, doc, start, end, page=1, rev=1):
    return {
        "chunk_id": cid,
        "document_id": doc,
        "document": f"d{doc}",
        "revision_id": rev,
        "generation_id": 1,
        "page": page,
        "page_label": "p",
        "start": start,
        "end": end,
        "heading": "",
        "mime": "text/plain",
        "score": 1.0,
    }


def test_packing_merges_neighbours_and_limits():
    text = "a" * 50 + " " + "b" * 50 + " " + "c" * 50
    hits = [_hit("c1", 1, 0, 50), _hit("c2", 1, 51, 101), _hit("c3", 2, 0, 20, rev=2)]
    ev, trace = pack(hits, {(1, 1): text, (2, 1): "z" * 30}, token_budget=1000)
    assert len(ev) == 2 and ev[0]["chunk_ids"] == ["c1", "c2"] and trace["merged"] == 1
    assert ev[0]["text"] == text[0:101] and [e["id"] for e in ev] == ["E1", "E2"]


def test_packing_per_document_cap_and_budget():
    text = " ".join(f"w{i}" for i in range(400))
    hits = [_hit(f"c{i}", 1, i * 100, i * 100 + 50) for i in range(4)]
    ev, trace = pack(hits, {(1, 1): text}, token_budget=10_000, per_doc=2)
    assert len(ev) == 3  # two, then one more in the second pass
    assert any(x["reason"] == "per-document limit" for x in trace["excluded"])
    ev2, trace2 = pack(hits, {(1, 1): text}, token_budget=20, per_doc=5)
    assert len(ev2) == 1 and any(x["reason"] == "token budget" for x in trace2["excluded"])
