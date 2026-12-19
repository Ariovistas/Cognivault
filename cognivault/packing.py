"""Evidence packing (plan C009).

Turns ranked chunks into a small, cited evidence set for the answer step:

* neighbouring chunks of the same page are merged into one span (the span's
  text is re-read from the page and re-hashed, so offsets stay exact),
* at most two spans per document at first, so one long file cannot crowd out
  the others (relaxed to three if there is room left),
* a token budget and an item limit.

Every candidate ends up in ``selected`` or ``excluded`` with a reason, which
the answer trace shows.
"""

from __future__ import annotations

from .chunker import sha256_text
from .textutil import approx_tokens

MERGE_GAP = 2  # characters between two chunks that still count as neighbours


def pack(
    hits: list[dict],
    page_text: dict[tuple[int, int], str],
    token_budget: int = 1800,
    max_items: int = 6,
    per_doc: int = 2,
) -> tuple[list[dict], dict]:
    """``page_text`` maps (revision_id, page ordinal) to the page's text."""
    spans: list[dict] = []
    excluded: list[dict] = []
    for h in hits:
        merged = False
        for s in spans:
            if (
                s["revision_id"] == h["revision_id"]
                and s["page"] == h["page"]
                and (h["start"] <= s["end"] + MERGE_GAP and h["end"] >= s["start"] - MERGE_GAP)
            ):
                s["start"], s["end"] = min(s["start"], h["start"]), max(s["end"], h["end"])
                s["chunk_ids"].append(h["chunk_id"])
                merged = True
                break
        if not merged:
            spans.append(
                {
                    **{
                        k: h[k]
                        for k in (
                            "document_id",
                            "document",
                            "revision_id",
                            "generation_id",
                            "page",
                            "page_label",
                            "start",
                            "end",
                            "heading",
                            "mime",
                            "score",
                        )
                    },
                    "chunk_ids": [h["chunk_id"]],
                }
            )

    selected: list[dict] = []
    tokens = 0
    per: dict[int, int] = {}
    deferred: list[dict] = []
    for cap, pool in ((per_doc, spans), (per_doc + 1, None)):
        pool = pool if pool is not None else deferred
        nxt = []
        for s in pool:
            text = page_text[(s["revision_id"], s["page"])][s["start"] : s["end"]]
            cost = approx_tokens(text)
            if len(selected) >= max_items:
                excluded.append({"chunk_ids": s["chunk_ids"], "reason": "evidence limit reached"})
            elif per.get(s["document_id"], 0) >= cap:
                nxt.append(s)
            elif tokens + cost > token_budget and selected:
                excluded.append({"chunk_ids": s["chunk_ids"], "reason": "token budget"})
            else:
                selected.append({**s, "text": text, "sha256": sha256_text(text), "tokens": cost})
                tokens += cost
                per[s["document_id"]] = per.get(s["document_id"], 0) + 1
        if pool is spans:
            deferred = nxt
        else:
            excluded.extend({"chunk_ids": s["chunk_ids"], "reason": "per-document limit"} for s in nxt)
    for i, s in enumerate(selected, 1):
        s["id"] = f"E{i}"
    return selected, {
        "tokens": tokens,
        "budget": token_budget,
        "selected": [s["id"] for s in selected],
        "excluded": excluded,
        "merged": sum(len(s["chunk_ids"]) - 1 for s in selected),
    }
