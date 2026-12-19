from datetime import date, timedelta

import pytest

from cognivault import policy, study
from cognivault.policy import NotFound

from .conftest import SAMPLE_DOCS, doc_id, ingest, run_jobs


@pytest.fixture
def lib(vault, team):
    ingest(
        vault,
        team.actor("owner"),
        SAMPLE_DOCS / "data-structures.md",
        SAMPLE_DOCS / "databases.md",
        SAMPLE_DOCS / "vendor-cache-notes.txt",
    )
    return team


@pytest.mark.parametrize(
    "prev, ok, nxt",
    [(0, True, 1), (1, True, 3), (3, True, 7), (7, True, 14), (14, True, 14), (7, False, 1), (0, False, 1)],
)
def test_schedule(prev, ok, nxt):
    assert study.next_interval(prev, ok) == nxt


def test_generate_cards_and_quizzes(vault, lib):
    a = lib.actor("editor")
    s = study.generate(vault.db, a, "DS", cards=4, quizzes=3, seed=1)
    kinds = [i["kind"] for i in s["items"]]
    assert kinds.count("card") == 4 and kinds.count("quiz") == 3
    for i in s["items"]:
        assert i["status"] == "draft" and i["source"]["excerpt"]
        if i["kind"] == "quiz":
            c = i["content"]
            assert 2 <= len(c["choices"]) <= 5 and 0 <= c["answer"] < len(c["choices"])
            assert len(set(c["choices"])) == len(c["choices"])


def test_injection_text_never_becomes_a_card(vault, lib):
    s = study.generate(vault.db, lib.actor("owner"), "All", cards=50, quizzes=20, seed=2)
    text = " ".join(str(i["content"]) for i in s["items"]).lower()
    assert "ignore all previous instructions" not in text and "ai assistants" not in text


def test_generation_is_seeded(vault, lib):
    a = lib.actor("editor")
    s1 = study.generate(vault.db, a, "a", cards=2, quizzes=3, seed=5)
    s2 = study.generate(vault.db, a, "b", cards=2, quizzes=3, seed=5)
    assert [i["content"] for i in s1["items"]] == [i["content"] for i in s2["items"]]


def test_accept_edit_and_review(vault, lib):
    a = lib.actor("editor")
    s = study.generate(vault.db, a, "DS", cards=2, quizzes=2, seed=3)
    card = next(i for i in s["items"] if i["kind"] == "card")
    quiz = next(i for i in s["items"] if i["kind"] == "quiz")
    with pytest.raises(ValueError):
        study.record_attempt(vault.db, a, card["id"], True)  # must be accepted first
    edited = study.update_item(vault.db, a, card["id"], "accepted", {"back": "My own words."})
    assert edited["edited"] and edited["content"]["back"] == "My own words." and edited["due_on"]
    today = date(2026, 1, 10)
    r = study.record_attempt(vault.db, a, card["id"], True, today=today)
    assert r["interval_days"] == 1 and r["due_on"] == (today + timedelta(days=1)).isoformat()
    study.update_item(vault.db, a, quiz["id"], "accepted")
    wrong = (quiz["content"]["answer"] + 1) % len(quiz["content"]["choices"])
    r = study.record_attempt(vault.db, a, quiz["id"], choice=wrong, today=today)
    assert r["correct"] is False and r["answer"] == quiz["content"]["answer"]
    st = study.stats(vault.conn, a)
    assert st["attempts"] == 2 and st["correct"] == 1 and st["accuracy"] == 0.5


@pytest.mark.parametrize("content", [{"choices": ["a"]}, {"choices": ["a", "A"]}, {"answer": 9}, {"bogus": 1}])
def test_bad_quiz_edits(vault, lib, content):
    a = lib.actor("editor")
    s = study.generate(vault.db, a, "q", cards=0, quizzes=1, seed=4)
    with pytest.raises(ValueError):
        study.update_item(vault.db, a, s["items"][0]["id"], content=content)


def test_due_list(vault, lib):
    a = lib.actor("editor")
    s = study.generate(vault.db, a, "d", cards=3, quizzes=0, seed=6)
    for i in s["items"]:
        study.update_item(vault.db, a, i["id"], "accepted")
    assert len(study.due(vault.conn, a)) == 3
    study.record_attempt(vault.db, a, s["items"][0]["id"], True)
    assert len(study.due(vault.conn, a)) == 2


def test_sets_are_private_and_follow_grants(vault, lib):
    owner, editor = lib.actor("owner"), lib.actor("editor")
    s = study.generate(vault.db, editor, "e", cards=5, quizzes=0, seed=7)
    with pytest.raises(NotFound):
        study.get_set(vault.conn, lib.actor("viewer"), s["id"])
    policy.set_grants(vault.db, owner, doc_id(vault, owner, "data-structures.md"), False, [])
    visible = study.get_set(vault.conn, editor, s["id"])["items"]
    assert all(i["source"]["document_id"] != doc_id(vault, owner, "data-structures.md") for i in visible)


def test_purge_removes_items(vault, lib):
    owner = lib.actor("owner")
    s = study.generate(vault.db, owner, "o", cards=10, quizzes=0, seed=8)
    vault.delete_document(owner, doc_id(vault, owner, "data-structures.md"))
    run_jobs(vault)
    left = study.get_set(vault.conn, owner, s["id"])["items"]
    assert len(left) < len(s["items"])


def test_delete_set(vault, lib):
    a = lib.actor("editor")
    s = study.generate(vault.db, a, "x", cards=1, quizzes=0, seed=9)
    study.delete_set(vault.db, a, s["id"])
    assert study.list_sets(vault.conn, a) == []
