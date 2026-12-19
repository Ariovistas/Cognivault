import pytest

from cognivault import graph, policy
from cognivault.policy import Forbidden, NotFound

from .conftest import SAMPLE_DOCS, doc_id, ingest, run_jobs


def test_extract_entities():
    found = graph.extract_entities(
        "TCP and UDP are transport protocols. The Domain Name System maps names. Study Notes follow."
    )
    labels = {e[1] for e in found}
    assert {"TCP", "UDP", "Domain Name System"} <= labels
    assert "Study Notes" not in labels


def test_node_key_normalises():
    assert graph.node_key("  Binary   Search Trees ") == graph.node_key("binary search tree")


@pytest.fixture
def g(vault, team):
    ingest(vault, team.actor("owner"), SAMPLE_DOCS / "computer-networks.md", SAMPLE_DOCS / "security-basics.md")
    return team


def test_view_and_focus(vault, g):
    owner = g.actor("owner")
    full = graph.view(vault.conn, owner)
    assert full["nodes"] and full["edges"]
    focus = graph.view(vault.conn, owner, "TCP", depth=1)
    labels = {n["label"] for n in focus["nodes"]}
    assert "TCP" in labels and len(labels) <= len(full["nodes"])
    node = next(n for n in focus["nodes"] if n["label"] == "TCP")
    detail = graph.node_detail(vault.conn, owner, node["id"])
    assert detail["mentions"][0]["document"] == "computer-networks.md"
    assert detail["neighbours"]


def test_graph_respects_grants(vault, g):
    owner, viewer = g.actor("owner"), g.actor("viewer")
    policy.set_grants(vault.db, owner, doc_id(vault, owner, "computer-networks.md"), False, [])
    labels = {n["label"] for n in graph.view(vault.conn, viewer)["nodes"]}
    assert "TCP" not in labels
    tcp = next(n["id"] for n in graph.view(vault.conn, owner)["nodes"] if n["label"] == "TCP")
    with pytest.raises(NotFound):
        graph.node_detail(vault.conn, viewer, tcp)


def test_review_and_add_relation(vault, g):
    owner = g.actor("owner")
    view = graph.view(vault.conn, owner)
    edge = view["edges"][0]
    assert graph.review_edge(vault.db, owner, edge["id"], "confirmed")["status"] == "confirmed"
    with pytest.raises(Forbidden):
        graph.review_edge(vault.db, g.actor("viewer"), edge["id"], "rejected")
    graph.review_edge(vault.db, owner, edge["id"], "rejected", "not related")
    assert edge["id"] not in {e["id"] for e in graph.view(vault.conn, owner)["edges"]}
    assert edge["id"] in {e["id"] for e in graph.view(vault.conn, owner, include_rejected=True)["edges"]}
    a, b = view["nodes"][0]["id"], view["nodes"][1]["id"]
    rel = graph.add_relation(vault.db, owner, a, b, "uses", "manual link")
    assert rel["method"] == "user" and rel["status"] == "confirmed"
    with pytest.raises(ValueError):
        graph.add_relation(vault.db, owner, a, a, "uses")
    with pytest.raises(ValueError):
        graph.add_relation(vault.db, owner, a, b, "loves")


def test_purge_removes_mentions(vault, g):
    owner = g.actor("owner")
    vault.delete_document(owner, doc_id(vault, owner, "computer-networks.md"))
    run_jobs(vault)
    assert "TCP" not in {n["label"] for n in graph.view(vault.conn, owner)["nodes"]}


def test_rebuild_is_stable(vault, g):
    owner = g.actor("owner")
    before = graph.view(vault.conn, owner)
    stats = graph.rebuild(vault.db, owner.workspace_id)
    after = graph.view(vault.conn, owner)
    assert stats and {n["label"] for n in before["nodes"]} == {n["label"] for n in after["nodes"]}


def test_lane_finds_concept_chunks(vault, g):
    owner = g.actor("owner")
    gens = policy.allowed_generations(vault.conn, owner)
    chunks = graph.lane(vault.conn, owner, "TCP", gens)
    assert chunks
    assert graph.lane(vault.conn, owner, "the of", gens) == []
