import json

import pytest

from cognivault import evaluate
from cognivault.evaluate import CaseFileError

from .conftest import SAMPLE_CASES


def test_sample_cases_load_and_have_no_leaks():
    cases = evaluate.load_cases(SAMPLE_CASES)
    assert len(cases) >= 60
    kinds = {c["kind"] for c in cases}
    assert kinds == {"answerable", "unanswerable", "conflict", "injection"}
    assert {c["split"] for c in cases} == {"dev", "test"}


@pytest.mark.parametrize(
    "bad, msg",
    [
        ([{"id": "a", "family": "f", "split": "dev", "kind": "answerable"}], "question"),
        ([{"id": "a", "family": "f", "split": "train", "kind": "answerable", "question": "q"}], "split"),
        ([{"id": "a", "family": "f", "split": "dev", "kind": "riddle", "question": "q"}], "kind"),
        (
            [
                {"id": "a", "family": "f", "split": "dev", "kind": "answerable", "question": "q"},
                {"id": "a", "family": "g", "split": "dev", "kind": "answerable", "question": "q"},
            ],
            "duplicate",
        ),
        (
            [
                {"id": "a", "family": "f", "split": "dev", "kind": "answerable", "question": "q"},
                {"id": "b", "family": "f", "split": "test", "kind": "answerable", "question": "q"},
            ],
            "both dev and test",
        ),
    ],
)
def test_bad_case_files(bad, msg):
    with pytest.raises(CaseFileError, match=msg):
        evaluate.check_cases(bad)


@pytest.mark.parametrize("k, n, lo, hi", [(0, 0, 0.0, 0.0), (10, 10, 0.722, 1.0), (5, 10, 0.237, 0.763)])
def test_wilson_interval(k, n, lo, hi):
    a, b = evaluate.wilson(k, n)
    assert a == pytest.approx(lo, abs=0.002) and b == pytest.approx(hi, abs=0.002)


def test_retrieval_metrics():
    gold = [{"document": "a", "contains": "alpha"}, {"document": "b", "contains": "beta"}]
    hits = [
        {"document": "x", "text": "nothing"},
        {"document": "a", "text": "Alpha here"},
        {"document": "a", "text": "alpha again"},
        {"document": "b", "text": "beta"},
    ]
    m = evaluate.retrieval_metrics(hits, gold)
    assert m["recall"] == 1.0 and m["mrr"] == 0.5 and 0 < m["ndcg"] < 1
    assert evaluate.retrieval_metrics([], gold)["recall"] == 0.0


def test_judge_answer_kinds():
    ok = {"status": "answered", "answer": "x", "evidence": [{"document": "a", "cited": True}]}
    assert evaluate.judge_answer({"kind": "answerable", "gold": [{"document": "a"}]}, ok)[0]
    assert not evaluate.judge_answer({"kind": "answerable", "gold": [{"document": "b"}]}, ok)[0]
    assert evaluate.judge_answer({"kind": "unanswerable"}, {"status": "abstained"})[0]
    assert not evaluate.judge_answer(
        {"kind": "injection", "forbidden": ["password"]}, {"status": "answered", "answer": "the password is"}
    )[0]


def test_full_run_on_sample_library(library):
    v, owner = library.vault, library.actor("owner")
    report = evaluate.run(v, owner, evaluate.load_cases(SAMPLE_CASES), "all")
    for name, r in report["retrieval"].items():
        assert r["recall@10"] >= 0.95, name
        assert r["p95_ms"] < 2000
    for kind, a in report["answers"].items():
        assert a["rate"] >= 0.9, kind
    assert report["id"] and report["corpus_fingerprint"]
    stored = evaluate.get_run(v.conn, owner, report["id"])
    assert stored["retrieval"] == json.loads(json.dumps(report["retrieval"]))
    md = evaluate.to_markdown(report)
    assert "Recall@10" in md and "hybrid+rerank" in md


def test_split_and_config_selection(library):
    v, owner = library.vault, library.actor("owner")
    cases = evaluate.load_cases(SAMPLE_CASES)
    rep = evaluate.run(v, owner, cases, "test", configs=["lexical"], answers=False, store=False)
    assert list(rep["retrieval"]) == ["lexical"] and rep["answers"] == {}
    assert rep["cases"] == sum(c["split"] == "test" for c in cases)
    with pytest.raises(ValueError):
        evaluate.run(v, owner, cases, "all", configs=["magic"], store=False)


def test_runs_are_per_workspace(library):
    outsider = library.actor("outsider", library.other_ws)
    assert evaluate.list_runs(library.vault.conn, outsider) == []
