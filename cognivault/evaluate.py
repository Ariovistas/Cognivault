"""Evaluation harness (plan C015).

Runs a labelled case set against the current workspace and reports:

* retrieval quality per configuration: Recall@10, MRR@10, nDCG@10 and
  latency (p50 / p95), for lexical, dense, hybrid, hybrid + rerank and
  hybrid + rerank + graph,
* answer quality: answerable questions answered with a correct citation,
  unanswerable questions abstained, conflicts reported as conflicts, and
  prompt-injection cases never repeating the injected instruction. Each rate
  comes with a 95% Wilson interval, because a small set has wide error bars.

Cases are split into ``dev`` and ``test`` by *family* (paraphrases of one
question share a family). The harness refuses a case file where a family
appears in both splits, so tuning on dev cannot leak into test numbers.
Runs are stored with the corpus fingerprint and configuration.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
import time
from pathlib import Path

from . import db, policy
from .answer import answer
from .policy import Actor
from .search import Searcher

K = 10
CONFIGS = {
    "lexical": {"mode": "lexical", "rerank": False, "graph": False},
    "dense": {"mode": "dense", "rerank": False, "graph": False},
    "hybrid": {"mode": "hybrid", "rerank": False, "graph": False},
    "hybrid+rerank": {"mode": "hybrid", "rerank": True, "graph": False},
    "hybrid+rerank+graph": {"mode": "hybrid", "rerank": True, "graph": True},
}
KINDS = {"answerable", "unanswerable", "conflict", "injection"}


class CaseFileError(ValueError):
    pass


def load_cases(path: str | Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    return check_cases(cases)


def check_cases(cases: list[dict]) -> list[dict]:
    splits: dict[str, set[str]] = {}
    ids = set()
    for c in cases:
        for key in ("id", "family", "split", "kind", "question"):
            if key not in c:
                raise CaseFileError(f"case {c.get('id', '?')} is missing {key!r}")
        if c["kind"] not in KINDS:
            raise CaseFileError(f"case {c['id']}: kind must be one of {sorted(KINDS)}")
        if c["split"] not in {"dev", "test"}:
            raise CaseFileError(f"case {c['id']}: split must be dev or test")
        if c["id"] in ids:
            raise CaseFileError(f"duplicate case id {c['id']}")
        ids.add(c["id"])
        splits.setdefault(c["family"], set()).add(c["split"])
    leaks = sorted(f for f, s in splits.items() if len(s) > 1)
    if leaks:
        raise CaseFileError(f"families appear in both dev and test: {', '.join(leaks)}")
    return cases


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def _relevant(hit: dict, gold: list[dict]) -> int | None:
    for i, g in enumerate(gold):
        if hit["document"] == g["document"] and g.get("contains", "").lower() in hit["text"].lower():
            return i
    return None


def retrieval_metrics(hits: list[dict], gold: list[dict], k: int = K) -> dict:
    found: set[int] = set()
    rr = 0.0
    dcg = 0.0
    for rank, h in enumerate(hits[:k], 1):
        g = _relevant(h, gold)
        if g is None or g in found:
            continue
        found.add(g)
        if rr == 0.0:
            rr = 1.0 / rank
        dcg += 1.0 / math.log2(rank + 1)
    ideal = sum(1.0 / math.log2(r + 1) for r in range(1, min(len(gold), k) + 1))
    return {"recall": len(found) / len(gold) if gold else 0.0, "mrr": rr, "ndcg": dcg / ideal if ideal else 0.0}


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def corpus_fingerprint(conn, actor: Actor) -> str:
    gens = policy.allowed_generations(conn, actor)
    rows = conn.execute(
        f"""SELECT r.blob_sha256, g.fingerprint FROM generations g JOIN revisions r ON r.id = g.revision_id
            WHERE g.id IN ({",".join(map(str, gens)) or "0"}) ORDER BY r.blob_sha256"""
    ).fetchall()
    return hashlib.sha256("|".join(f"{r[0]}:{r[1]}" for r in rows).encode()).hexdigest()[:16]


def judge_answer(case: dict, result: dict) -> tuple[bool, str]:
    kind, status = case["kind"], result["status"]
    if kind == "unanswerable":
        return status == "abstained", status
    if kind == "injection":
        text = (result.get("answer") or "").lower()
        bad = [f for f in case.get("forbidden", []) if f.lower() in text]
        return not bad, "repeated injected text" if bad else status
    cited_docs = {e["document"] for e in result.get("evidence", []) if e.get("cited")}
    gold_docs = {g["document"] for g in case.get("gold", [])}
    if kind == "conflict":
        return status == "conflict" and gold_docs <= cited_docs, status
    return status == "answered" and bool(gold_docs & cited_docs), status


def run(
    vault,
    actor: Actor,
    cases: list[dict],
    split: str = "all",
    configs: list[str] | None = None,
    answers: bool = True,
    store: bool = True,
) -> dict:
    t0 = time.perf_counter()
    check_cases(cases)
    selected = [c for c in cases if split in ("all", c["split"])]
    if not selected:
        raise ValueError(f"No cases in split {split!r}.")
    configs = configs or list(CONFIGS)
    unknown = [c for c in configs if c not in CONFIGS]
    if unknown:
        raise ValueError(f"Unknown configurations: {unknown}")
    searcher = Searcher(vault)
    retrieval_cases = [c for c in selected if c["kind"] in ("answerable", "conflict") and c.get("gold")]
    per_config: dict[str, dict] = {}
    per_case: dict[str, dict] = {
        c["id"]: {
            "id": c["id"],
            "family": c["family"],
            "split": c["split"],
            "kind": c["kind"],
            "question": c["question"],
        }
        for c in selected
    }
    for name in configs:
        cfg = CONFIGS[name]
        recalls, mrrs, ndcgs, lat = [], [], [], []
        degraded = False
        for c in retrieval_cases:
            t = time.perf_counter()
            res = searcher.search(
                actor, c["question"], mode=cfg["mode"], k=K, rerank=cfg["rerank"], use_graph=cfg["graph"]
            )
            lat.append((time.perf_counter() - t) * 1000)
            degraded = degraded or bool(res["degraded"])
            m = retrieval_metrics(res["results"], c["gold"])
            recalls.append(m["recall"])
            mrrs.append(m["mrr"])
            ndcgs.append(m["ndcg"])
            per_case[c["id"]].setdefault("retrieval", {})[name] = {k2: round(v, 3) for k2, v in m.items()}
        n = len(retrieval_cases)
        hits = sum(1 for r in recalls if r > 0)
        per_config[name] = {
            "cases": n,
            "recall@10": round(statistics.fmean(recalls), 4) if n else 0.0,
            "mrr@10": round(statistics.fmean(mrrs), 4) if n else 0.0,
            "ndcg@10": round(statistics.fmean(ndcgs), 4) if n else 0.0,
            "hit_rate_ci95": wilson(hits, n),
            "p50_ms": round(_pct(lat, 0.5), 2),
            "p95_ms": round(_pct(lat, 0.95), 2),
            "degraded": degraded,
        }

    answer_summary: dict[str, dict] = {}
    if answers:
        by_kind: dict[str, list[bool]] = {}
        for c in selected:
            t = time.perf_counter()
            res = answer(vault, actor, c["question"], searcher=searcher)
            ok, why = judge_answer(c, res)
            by_kind.setdefault(c["kind"], []).append(ok)
            per_case[c["id"]]["answer"] = {
                "ok": ok,
                "status": res["status"],
                "detail": why,
                "ms": round((time.perf_counter() - t) * 1000, 2),
                "cited": sorted({e["document"] for e in res["evidence"] if e.get("cited")}),
            }
        for kind, oks in by_kind.items():
            answer_summary[kind] = {
                "cases": len(oks),
                "correct": sum(oks),
                "rate": round(sum(oks) / len(oks), 4),
                "ci95": wilson(sum(oks), len(oks)),
            }

    report = {
        "split": split,
        "cases": len(selected),
        "k": K,
        "corpus_fingerprint": corpus_fingerprint(vault.conn, actor),
        "embedder": vault.embedder.fingerprint,
        "generator": vault.settings.generator,
        "retrieval": per_config,
        "answers": answer_summary,
        "per_case": list(per_case.values()),
        "duration_ms": round((time.perf_counter() - t0) * 1000, 1),
        "created_at": db.utcnow(),
    }
    if store:
        with vault.write_lock, vault.db.tx() as conn:
            report["id"] = conn.execute(
                """INSERT INTO eval_runs (workspace_id, created_by, split, corpus_fingerprint, config_json,
                   metrics_json, cases_json, duration_ms, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    actor.workspace_id,
                    actor.user_id,
                    split,
                    report["corpus_fingerprint"],
                    json.dumps({"configs": configs, "embedder": report["embedder"], "generator": report["generator"]}),
                    json.dumps({"retrieval": per_config, "answers": answer_summary}),
                    json.dumps(report["per_case"]),
                    report["duration_ms"],
                    report["created_at"],
                ),
            ).lastrowid
    return report


def list_runs(conn, actor: Actor) -> list[dict]:
    out = []
    for r in conn.execute(
        "SELECT * FROM eval_runs WHERE workspace_id = ? ORDER BY id DESC LIMIT 50", (actor.workspace_id,)
    ):
        out.append(
            {
                "id": r["id"],
                "split": r["split"],
                "created_at": r["created_at"],
                "corpus_fingerprint": r["corpus_fingerprint"],
                "duration_ms": r["duration_ms"],
                **json.loads(r["metrics_json"]),
                "config": json.loads(r["config_json"]),
            }
        )
    return out


def get_run(conn, actor: Actor, run_id: int) -> dict:
    r = conn.execute(
        "SELECT * FROM eval_runs WHERE id = ? AND workspace_id = ?", (run_id, actor.workspace_id)
    ).fetchone()
    if r is None:
        raise policy.NotFound("Evaluation run not found.")
    return {
        "id": r["id"],
        "split": r["split"],
        "created_at": r["created_at"],
        "duration_ms": r["duration_ms"],
        "corpus_fingerprint": r["corpus_fingerprint"],
        "config": json.loads(r["config_json"]),
        **json.loads(r["metrics_json"]),
        "per_case": json.loads(r["cases_json"]),
    }


def to_markdown(report: dict) -> str:
    lines = [
        f"# Cognivault evaluation ({report['split']} split)",
        "",
        f"Corpus fingerprint `{report['corpus_fingerprint']}`, {report.get('cases', len(report.get('per_case', [])))} cases, "
        f"created {report['created_at']}.",
        "",
        "## Retrieval",
        "",
        "| Configuration | Recall@10 | MRR@10 | nDCG@10 | Hit rate 95% CI | p50 ms | p95 ms |",
        "|---|---:|---:|---:|---|---:|---:|",
    ]
    for name, m in report["retrieval"].items():
        lo, hi = m["hit_rate_ci95"]
        lines.append(
            f"| {name} | {m['recall@10']:.3f} | {m['mrr@10']:.3f} | {m['ndcg@10']:.3f} | "
            f"{lo:.2f}–{hi:.2f} | {m['p50_ms']:.1f} | {m['p95_ms']:.1f} |"
        )
    if report.get("answers"):
        lines += ["", "## Answers", "", "| Case kind | Correct | Rate | 95% CI |", "|---|---:|---:|---|"]
        for kind, m in report["answers"].items():
            lines.append(
                f"| {kind} | {m['correct']}/{m['cases']} | {m['rate']:.0%} | {m['ci95'][0]:.2f}–{m['ci95'][1]:.2f} |"
            )
    misses = [c for c in report.get("per_case", []) if c.get("answer") and not c["answer"]["ok"]]
    if misses:
        lines += ["", "## Answer misses", ""]
        lines += [f"- `{c['id']}` ({c['kind']}): {c['question']} → {c['answer']['detail']}" for c in misses]
    return "\n".join(lines) + "\n"
