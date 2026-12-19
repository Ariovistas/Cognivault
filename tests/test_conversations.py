import pytest

from cognivault import conversations as cv
from cognivault import policy
from cognivault.policy import NotFound

from .conftest import SAMPLE_DOCS, doc_id, ingest


@pytest.fixture
def small(vault, team):
    owner = team.actor("owner")
    ingest(vault, owner, SAMPLE_DOCS / "data-structures.md", SAMPLE_DOCS / "databases.md")
    return team


def test_rewrite_carries_earlier_terms():
    rq = cv.rewrite_query("How is it different from a queue?", ["What is a stack?"])
    assert "stack" in rq.lower() and rq.startswith("How is it different")
    assert cv.rewrite_query("What is a primary key?", []) == "What is a primary key?"


def test_follow_up_uses_context(vault, small):
    a = small.actor("editor")
    c = cv.create(vault.db, a)
    first = cv.ask(vault, a, c["id"], "What is a stack?")
    second = cv.ask(vault, a, c["id"], "How is it different from a queue?")
    assert first["status"] == second["status"] == "answered"
    assert "stack" in second["trace"]["retrieval_query"].lower()
    conv = cv.get(vault.conn, a, c["id"])
    assert [t["seq"] for t in conv["turns"]] == [1, 2]
    assert conv["title"] == "What is a stack?"
    assert cv.list_for(vault.conn, a)[0]["turns"] == 2


def test_conversations_are_private(vault, small):
    c = cv.create(vault.db, small.actor("editor"), "mine")
    with pytest.raises(NotFound):
        cv.get(vault.conn, small.actor("viewer"), c["id"])
    with pytest.raises(NotFound):
        cv.ask(vault, small.actor("owner"), c["id"], "What is a stack?")
    assert cv.list_for(vault.conn, small.actor("viewer")) == []


def test_turn_hidden_after_access_removed(vault, small):
    owner, viewer = small.actor("owner"), small.actor("viewer")
    c = cv.create(vault.db, viewer)
    cv.ask(vault, viewer, c["id"], "What is a stack?")
    policy.set_grants(vault.db, owner, doc_id(vault, owner, "data-structures.md"), False, [])
    turn = cv.get(vault.conn, viewer, c["id"])["turns"][0]
    assert turn["hidden"] and "result" not in turn and turn["retrieval_query"] is None


def test_deleting_a_source_redacts_turns(vault, small):
    from .conftest import run_jobs

    owner = small.actor("owner")
    c = cv.create(vault.db, owner)
    cv.ask(vault, owner, c["id"], "What is a stack?")
    vault.delete_document(owner, doc_id(vault, owner, "data-structures.md"))
    run_jobs(vault)
    turn = cv.get(vault.conn, owner, c["id"])["turns"][0]
    assert turn["question"] is None and "deleted" in turn["hidden"]
    stored = vault.conn.execute("SELECT question, answer_json FROM turns").fetchone()
    assert stored["question"] == "[removed]" and "stack" not in stored["answer_json"].lower()


def test_feedback(vault, small):
    a = small.actor("editor")
    c = cv.create(vault.db, a)
    t = cv.ask(vault, a, c["id"], "What is a primary key?")
    assert cv.feedback(vault.db, a, t["turn_id"], 1, "helpful")["feedback"] == 1
    assert cv.get(vault.conn, a, c["id"])["turns"][0]["feedback"] == 1
    with pytest.raises(ValueError):
        cv.feedback(vault.db, a, t["turn_id"], 5)
    with pytest.raises(NotFound):
        cv.feedback(vault.db, small.actor("viewer"), t["turn_id"], -1)


def test_delete_conversation(vault, small):
    a = small.actor("editor")
    c = cv.create(vault.db, a)
    cv.ask(vault, a, c["id"], "What is a queue?")
    cv.delete(vault.db, a, c["id"])
    with pytest.raises(NotFound):
        cv.get(vault.conn, a, c["id"])
    assert vault.conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0


def test_standalone_question_is_not_rewritten():
    prev = ["How much is the final exam worth?"]
    assert cv.rewrite_query("What is the capital of France?", prev) == "What is the capital of France?"
    assert "exam" in cv.rewrite_query("And the midterm?", prev)


def test_off_topic_question_in_a_conversation_still_abstains(library):
    v, viewer = library.vault, library.actor("editor")
    c = cv.create(v.db, viewer)
    assert cv.ask(v, viewer, c["id"], "How much is the final exam worth?")["status"] == "conflict"
    assert cv.ask(v, viewer, c["id"], "What is the capital of France?")["status"] == "abstained"
