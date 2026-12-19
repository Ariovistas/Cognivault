"""Retrieval (plan C007, C008, C009).

Lanes:

* lexical: SQLite FTS5 with BM25, headings weighted twice as much as body
  text; ``"quoted phrases"`` must match exactly,
* dense: exact cosine search over the active generations' vectors (NumPy),
* graph (optional): chunks that mention concepts named in the query.

Lanes are fused with Reciprocal Rank Fusion (k = 60), optionally reranked,
then *hydrated* from the canonical tables. Permission is checked before
retrieval (only allowed generations are searched) and again at hydration,
so a grant removed mid-query cannot leak a result.

When the embedder is unreachable, hybrid search falls back to lexical and
says so (``degraded``) instead of failing.
"""

from __future__ import annotations

import re
import time

import numpy as np

from . import graph, policy
from . import rerank as rr
from .embeddings import EmbedderUnavailable
from .policy import Actor
from .textutil import STOPWORDS, words

RRF_K = 60
POOL = 50
MODES = ("lexical", "dense", "hybrid")
_PHRASE = re.compile(r'"([^"]{2,200})"')


def fts_query(query: str) -> tuple[str | None, list[str]]:
    """Build a safe FTS5 MATCH expression: required phrases AND any of the remaining terms."""
    phrases = [" ".join(words(p)) for p in _PHRASE.findall(query)]
    phrases = [p for p in phrases if p]
    rest = _PHRASE.sub(" ", query)
    terms = []
    for w in words(rest):
        if w not in STOPWORDS and w not in terms:
            terms.append(w)
    if not terms:
        terms = [w for w in words(rest) if w not in terms][:8]
    parts = [f'"{p}"' for p in phrases]
    if terms:
        parts.append("(" + " OR ".join(f'"{t}"' for t in terms[:32]) + ")")
    return (" AND ".join(parts) if parts else None), phrases


class Searcher:
    def __init__(self, vault):
        self.vault = vault
        self._cache: dict = {}

    # ------------------------------------------------------------ lanes
    def lexical(self, query: str, gens: list[int], limit: int = POOL) -> list[str]:
        expr, _ = fts_query(query)
        if not expr or not gens:
            return []
        gl = ",".join(str(g) for g in gens)
        rows = self.vault.conn.execute(
            f"""SELECT f.chunk_id FROM chunks_fts f JOIN chunks c ON c.id = f.chunk_id
                WHERE chunks_fts MATCH ? AND c.generation_id IN ({gl})
                ORDER BY bm25(chunks_fts, 2.0, 1.0, 0.0), f.chunk_id LIMIT ?""",
            (expr, limit),
        ).fetchall()
        return [r[0] for r in rows]

    def _matrix(self, gens: list[int]) -> tuple[list[str], np.ndarray | None]:
        fp = self.vault.embedder.fingerprint
        key = (fp, tuple(sorted(gens)))
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        gl = ",".join(str(g) for g in gens)
        rows = self.vault.conn.execute(
            f"""SELECT v.chunk_id, v.vec FROM chunk_vectors v JOIN chunks c ON c.id = v.chunk_id
                WHERE c.generation_id IN ({gl}) AND v.fingerprint = ? ORDER BY v.chunk_id""",
            (fp,),
        ).fetchall()
        ids = [r[0] for r in rows]
        mat = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows]) if rows else None
        if len(self._cache) > 32:
            self._cache.clear()
        self._cache[key] = (ids, mat)
        return ids, mat

    def dense(self, query: str, gens: list[int], limit: int = POOL) -> list[str]:
        if not gens:
            return []
        ids, mat = self._matrix(gens)
        if mat is None:
            return []
        q = self.vault.embedder.embed([query])[0].astype(np.float32)
        sims = mat @ q
        order = np.lexsort((np.arange(len(ids)), -sims))[:limit]
        return [ids[i] for i in order if sims[i] > 0]

    # ------------------------------------------------------------ main
    def search(
        self,
        actor: Actor,
        query: str,
        mode: str = "hybrid",
        k: int = 10,
        document_ids=None,
        mimes=None,
        rerank: bool | None = None,
        use_graph: bool = False,
        explain: bool = False,
    ) -> dict:
        query = (query or "").strip()
        if not query:
            raise ValueError("Type something to search for.")
        if len(query) > 2000:
            raise ValueError("The query is too long (2,000 characters at most).")
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        k = max(1, min(int(k), 50))
        if rerank is None:
            rerank = self.vault.settings.reranker != "none"
        t0 = time.perf_counter()
        conn = self.vault.conn
        gens = policy.allowed_generations(conn, actor, document_ids, mimes)
        timings: dict[str, float] = {}
        lanes: dict[str, list[str]] = {}
        degraded = None

        if mode in ("lexical", "hybrid"):
            t = time.perf_counter()
            lanes["lexical"] = self.lexical(query, gens)
            timings["lexical_ms"] = (time.perf_counter() - t) * 1000
        if mode in ("dense", "hybrid"):
            t = time.perf_counter()
            try:
                lanes["dense"] = self.dense(query, gens)
            except EmbedderUnavailable as exc:
                if mode == "dense":
                    raise
                degraded = f"Semantic search is unavailable ({exc}); showing keyword results only."
            timings["dense_ms"] = (time.perf_counter() - t) * 1000
        if use_graph:
            t = time.perf_counter()
            lanes["graph"] = graph.lane(conn, actor, query, gens)
            timings["graph_ms"] = (time.perf_counter() - t) * 1000

        fused: dict[str, float] = {}
        ranks: dict[str, dict[str, int]] = {}
        for lane, ids in lanes.items():
            weight = 0.5 if lane == "graph" else 1.0
            for rank, cid in enumerate(ids, 1):
                fused[cid] = fused.get(cid, 0.0) + weight / (RRF_K + rank)
                ranks.setdefault(cid, {})[lane] = rank
        ordered = sorted(fused, key=lambda c: (-fused[c], c))[:POOL]
        hits = self.hydrate(actor, ordered, gens)
        for h in hits:
            h["score"] = round(fused[h["chunk_id"]], 6)
            h["lanes"] = ranks[h["chunk_id"]]
        if rerank and hits:
            t = time.perf_counter()
            hits = rr.rerank(query, hits)
            timings["rerank_ms"] = (time.perf_counter() - t) * 1000
        hits = hits[:k]
        timings["total_ms"] = (time.perf_counter() - t0) * 1000
        out = {
            "query": query,
            "mode": mode,
            "reranked": bool(rerank),
            "graph": use_graph,
            "results": hits,
            "degraded": degraded,
            "searched_documents": len(gens),
            "timings": {k2: round(v, 2) for k2, v in timings.items()},
        }
        if explain:
            out["trace"] = {
                "fts": fts_query(query)[0],
                "lanes": {n: ids[:k] for n, ids in lanes.items()},
                "reranker": rr.NAME if rerank else None,
                "rrf_k": RRF_K,
                "embedder": self.vault.embedder.fingerprint,
            }
        return out

    def hydrate(self, actor: Actor, chunk_ids: list[str], gens: list[int] | None = None) -> list[dict]:
        """Canonical rows for chunk IDs, dropping any whose generation the actor may no longer read."""
        if not chunk_ids:
            return []
        allowed = set(policy.allowed_generations(self.vault.conn, actor))
        if gens is not None:
            allowed &= set(gens)
        marks = ",".join("?" * len(chunk_ids))
        rows = self.vault.conn.execute(
            f"""SELECT c.id, c.generation_id, c.start_offset, c.end_offset, c.heading, c.text, c.text_sha256,
                       p.ordinal, p.label, p.method, r.id AS revision_id, r.mime, d.id AS document_id, d.display_name
                FROM chunks c JOIN pages p ON p.id = c.page_id JOIN revisions r ON r.id = p.revision_id
                JOIN documents d ON d.id = r.document_id WHERE c.id IN ({marks})""",
            chunk_ids,
        ).fetchall()
        by_id = {r["id"]: r for r in rows}
        out = []
        for cid in chunk_ids:
            r = by_id.get(cid)
            if r is None or r["generation_id"] not in allowed:
                continue
            out.append(
                {
                    "chunk_id": cid,
                    "generation_id": r["generation_id"],
                    "document_id": r["document_id"],
                    "document": r["display_name"],
                    "revision_id": r["revision_id"],
                    "mime": r["mime"],
                    "page": r["ordinal"],
                    "page_label": r["label"],
                    "page_method": r["method"],
                    "start": r["start_offset"],
                    "end": r["end_offset"],
                    "heading": r["heading"],
                    "text": r["text"],
                    "sha256": r["text_sha256"],
                }
            )
        return out
