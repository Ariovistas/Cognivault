"""Reranking (plan C009).

The built-in reranker (``overlap-proximity-v1``) needs no model download. It
scores each candidate on four visible signals:

* coverage: share of the query's content terms found in the chunk (0.55),
* bigrams: share of the query's adjacent term pairs found in order (0.20),
* proximity: how tightly the matched terms cluster in the chunk (0.15),
* heading: query terms that appear in the chunk's section heading (0.10).

The score is blended with the fusion score, so a candidate can move up or
down but never appears from nowhere. Every factor is returned for the trace.
"""

from __future__ import annotations

from .textutil import STOPWORDS, content_terms, stem, words

NAME = "overlap-proximity-v1"
WEIGHTS = {"coverage": 0.55, "bigrams": 0.20, "proximity": 0.15, "heading": 0.10}
BLEND = 0.5  # share of the final score that comes from the reranker


def _stems(text: str) -> list[str]:
    return [stem(w) for w in words(text) if w not in STOPWORDS]


def score(query: str, text: str, heading: str = "") -> dict:
    q = content_terms(query)
    if not q:
        return {"score": 0.0, **{k: 0.0 for k in WEIGHTS}}
    toks = _stems(text)
    positions: dict[str, list[int]] = {}
    for i, t in enumerate(toks):
        positions.setdefault(t, []).append(i)
    matched = [t for t in q if t in positions]
    coverage = len(matched) / len(q)
    pairs = list(zip(q, q[1:]))
    bigram_hits = 0
    joined = set(zip(toks, toks[1:]))
    for p in pairs:
        if p in joined:
            bigram_hits += 1
    bigrams = bigram_hits / len(pairs) if pairs else coverage
    if len(matched) >= 2:
        firsts = sorted(positions[t][0] for t in matched)
        span = firsts[-1] - firsts[0] + 1
        proximity = min(1.0, len(matched) / span * 2)
    else:
        proximity = coverage
    h = set(_stems(heading))
    heading_score = sum(1 for t in q if t in h) / len(q) if h else 0.0
    parts = {"coverage": coverage, "bigrams": bigrams, "proximity": proximity, "heading": heading_score}
    total = sum(WEIGHTS[k] * v for k, v in parts.items())
    return {"score": round(total, 4), **{k: round(v, 4) for k, v in parts.items()}}


def rerank(query: str, hits: list[dict], depth: int = 30) -> list[dict]:
    """Reorder the first ``depth`` hits; the rest keep their fusion order below them."""
    head, tail = hits[:depth], hits[depth:]
    if not head:
        return hits
    top = max(h["score"] for h in head) or 1.0
    for h in head:
        r = score(query, h["text"], h.get("heading", ""))
        h["rerank"] = r
        h["fusion_score"] = h["score"]
        h["score"] = round((1 - BLEND) * (h["score"] / top) + BLEND * r["score"], 6)
    head.sort(key=lambda h: (-h["score"], h["chunk_id"]))
    return head + tail
