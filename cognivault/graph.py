"""Knowledge graph of the workspace (plan C010).

Entities are found with transparent rules, not a model:

* acronyms (``TCP``, ``RAG``, ``BM25``),
* capitalized multi-word terms (``Binary Search Tree``),
* defined terms (``A stack is a ...`` gives ``stack``).

Every node keeps its mentions as exact page offsets, so each node and edge
can be traced back to the sentence it came from. Edges start as
*co-occurrence candidates* (two entities in the same chunk). People review
them: confirm, reject, or add their own typed relation. Visibility follows
the same document grants as search, so a node or edge with no evidence the
reader may see is not shown at all.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict

from . import db, policy
from .policy import Actor, NotFound
from .textutil import STOPWORDS, content_terms

RELATIONS = ("related-to", "is-a", "part-of", "uses", "contrasts-with", "co-occurs")
USER_RELATIONS = RELATIONS[:-1]
MAX_ENTITIES_PER_CHUNK = 12

_ACRONYM = re.compile(r"\b([A-Z][A-Z0-9]{1,7})(s)?\b")
_CAPS = re.compile(r"\b([A-Z][a-z0-9]+(?:[ -](?:of |and |the )?[A-Z][a-zA-Z0-9]+){1,3})\b")
_DEFN = re.compile(
    r"(?:^|(?<=[.!?\n])\s*)(?:An?|The)\s+([a-z][a-z-]+(?: [a-z][a-z-]+){0,3}?)\s+(?:is|are)\s+(?:a|an|the|one)\b"
)
_NOT_ACRONYMS = {"OK", "AM", "PM", "US", "UK", "EU", "ID", "IT", "OR", "AND", "NOT", "THE", "FAQ", "TODO", "NB"}
_WEAK_STARTS = {
    "the",
    "a",
    "an",
    "this",
    "that",
    "these",
    "those",
    "each",
    "every",
    "in",
    "on",
    "for",
    "when",
    "if",
    "while",
    "after",
    "before",
    "both",
    "some",
    "most",
    "many",
    "section",
    "page",
    "chapter",
    "figure",
    "table",
    "note",
    "example",
}
_GENERIC_ENDS = {
    "notes",
    "note",
    "guide",
    "overview",
    "introduction",
    "summary",
    "chapter",
    "basics",
    "handbook",
    "section",
    "contents",
    "appendix",
}


def node_key(label: str) -> str:
    words = label.lower().replace("-", " ").split()
    if words and len(words[-1]) > 3 and words[-1].endswith("s") and not words[-1].endswith("ss"):
        words[-1] = words[-1][:-1]
    return " ".join(words)


def extract_entities(text: str) -> list[tuple[str, str, str, int, int]]:
    """Return (key, label, kind, start, end) with offsets into ``text``."""
    found: dict[tuple[int, int], tuple[str, str, str, int, int]] = {}
    for m in _ACRONYM.finditer(text):
        token = m.group(1)
        if token in _NOT_ACRONYMS or sum(c.isupper() for c in token) < 2:
            continue
        found[(m.start(1), m.end(1))] = (token.lower(), token, "acronym", m.start(1), m.end(1))
    for m in _CAPS.finditer(text):
        label = m.group(1)
        parts = label.split()
        while parts and parts[0].lower() in _WEAK_STARTS:
            parts = parts[1:]
        if len(parts) < 2 or all(p.lower() in STOPWORDS for p in parts):
            continue
        if parts[-1].lower() in _GENERIC_ENDS:
            continue
        label = " ".join(parts)
        start = m.start(1) + m.group(1).index(parts[0])
        end = start + len(label)
        if any(s <= start < e or s < end <= e for s, e in found):
            continue
        found[(start, end)] = (node_key(label), label, "term", start, end)
    for m in _DEFN.finditer(text):
        label = m.group(1).strip()
        if label.split()[0] in _WEAK_STARTS or len(label) < 3 or not content_terms(label):
            continue
        s, e = m.start(1), m.end(1)
        found.setdefault((s, e), (node_key(label), label, "concept", s, e))
    out = sorted(found.values(), key=lambda t: t[3])
    seen: set[str] = set()
    unique = []
    for item in out:
        if item[0] in seen or len(item[0]) < 2:
            continue
        seen.add(item[0])
        unique.append(item)
    return unique[:MAX_ENTITIES_PER_CHUNK]


def _node_id(conn: sqlite3.Connection, ws: int, key: str, label: str, kind: str) -> int:
    row = conn.execute("SELECT id FROM graph_nodes WHERE workspace_id = ? AND key = ?", (ws, key)).fetchone()
    if row:
        return row[0]
    return conn.execute(
        "INSERT INTO graph_nodes (workspace_id, key, label, kind) VALUES (?,?,?,?)", (ws, key, label, kind)
    ).lastrowid


def index_generation(conn: sqlite3.Connection, workspace_id: int, generation_id: int) -> dict:
    """Add mentions and co-occurrence candidates for one staged generation (inside the caller's transaction)."""
    chunks = conn.execute(
        "SELECT id, start_offset, text FROM chunks WHERE generation_id = ? ORDER BY ordinal", (generation_id,)
    ).fetchall()
    mentions = edges = 0
    now = db.utcnow()
    for ch in chunks:
        ents = extract_entities(ch["text"])
        ids = []
        for key, label, kind, s, e in ents:
            nid = _node_id(conn, workspace_id, key, label, kind)
            ids.append(nid)
            conn.execute(
                """INSERT OR IGNORE INTO graph_mentions (node_id, chunk_id, generation_id, start_offset, end_offset)
                   VALUES (?,?,?,?,?)""",
                (nid, ch["id"], generation_id, ch["start_offset"] + s, ch["start_offset"] + e),
            )
            mentions += 1
        uniq = sorted(set(ids))
        for i, a in enumerate(uniq):
            for b in uniq[i + 1 :]:
                conn.execute(
                    """INSERT OR IGNORE INTO graph_edges (workspace_id, src_id, dst_id, relation, method, created_at)
                       VALUES (?,?,?,'co-occurs','co-occurrence',?)""",
                    (workspace_id, a, b, now),
                )
                eid = conn.execute(
                    "SELECT id FROM graph_edges WHERE workspace_id = ? AND src_id = ? AND dst_id = ? AND relation = 'co-occurs'",
                    (workspace_id, a, b),
                ).fetchone()[0]
                conn.execute(
                    "INSERT OR IGNORE INTO edge_evidence (edge_id, chunk_id, generation_id) VALUES (?,?,?)",
                    (eid, ch["id"], generation_id),
                )
                edges += 1
    return {"mentions": mentions, "edge_links": edges}


def drop_generation(conn: sqlite3.Connection, generation_id: int) -> None:
    """Remove graph evidence of a retired or purged generation; prune empty candidate edges."""
    conn.execute("DELETE FROM graph_mentions WHERE generation_id = ?", (generation_id,))
    conn.execute("DELETE FROM edge_evidence WHERE generation_id = ?", (generation_id,))
    conn.execute(
        """DELETE FROM graph_edges WHERE method = 'co-occurrence' AND status != 'rejected'
           AND NOT EXISTS (SELECT 1 FROM edge_evidence ev WHERE ev.edge_id = graph_edges.id)"""
    )


def _visible(conn: sqlite3.Connection, actor: Actor) -> tuple[dict[int, int], dict[int, int]]:
    """Node mention counts and edge evidence counts over generations the actor may read."""
    gens = policy.allowed_generations(conn, actor)
    if not gens:
        return {}, {}
    gl = ",".join(str(g) for g in gens)
    nodes = {
        r[0]: r[1]
        for r in conn.execute(
            f"""SELECT m.node_id, COUNT(*) FROM graph_mentions m JOIN graph_nodes n ON n.id = m.node_id
            WHERE n.workspace_id = ? AND m.generation_id IN ({gl}) GROUP BY m.node_id""",
            (actor.workspace_id,),
        )
    }
    edges = {
        r[0]: r[1]
        for r in conn.execute(
            f"""SELECT ev.edge_id, COUNT(*) FROM edge_evidence ev JOIN graph_edges e ON e.id = ev.edge_id
            WHERE e.workspace_id = ? AND ev.generation_id IN ({gl}) GROUP BY ev.edge_id""",
            (actor.workspace_id,),
        )
    }
    return nodes, edges


def view(
    conn: sqlite3.Connection,
    actor: Actor,
    focus: str | None = None,
    depth: int = 2,
    limit: int = 100,
    include_rejected: bool = False,
    min_weight: int = 1,
) -> dict:
    """A bounded subgraph: the busiest nodes, or the neighbourhood of a focus term."""
    limit = max(1, min(limit, 200))
    depth = max(1, min(depth, 3))
    node_counts, edge_counts = _visible(conn, actor)
    if not node_counts:
        return {"nodes": [], "edges": [], "truncated": False, "focus": None}
    rows = conn.execute(
        f"""SELECT * FROM graph_edges WHERE workspace_id = ? AND src_id IN ({",".join(map(str, node_counts))})
            AND dst_id IN ({",".join(map(str, node_counts))})""",
        (actor.workspace_id,),
    ).fetchall()
    edges = []
    for e in rows:
        weight = edge_counts.get(e["id"], 0)
        if e["method"] == "co-occurrence" and weight < min_weight:
            continue
        if e["status"] == "rejected" and not include_rejected:
            continue
        edges.append(
            {
                "id": e["id"],
                "src": e["src_id"],
                "dst": e["dst_id"],
                "relation": e["relation"],
                "method": e["method"],
                "status": e["status"],
                "weight": weight,
                "note": e["note"],
            }
        )
    adj: dict[int, set[int]] = defaultdict(set)
    for e in edges:
        adj[e["src"]].add(e["dst"])
        adj[e["dst"]].add(e["src"])

    focus_id = None
    if focus:
        key = node_key(focus.strip())
        row = conn.execute(
            "SELECT id FROM graph_nodes WHERE workspace_id = ? AND (key = ? OR id = ?)",
            (actor.workspace_id, key, focus if str(focus).isdigit() else -1),
        ).fetchone()
        if row is None or row[0] not in node_counts:
            raise NotFound(f"No visible concept named {focus!r}.")
        focus_id = row[0]
        keep, frontier = {focus_id}, {focus_id}
        for _ in range(depth):
            nxt = set()
            for n in frontier:
                nxt |= adj[n]
            frontier = nxt - keep
            keep |= frontier
        ranked = sorted(keep, key=lambda n: (n != focus_id, -node_counts.get(n, 0)))
    else:
        degree = Counter()
        for e in edges:
            degree[e["src"]] += e["weight"] or 1
            degree[e["dst"]] += e["weight"] or 1
        ranked = sorted(node_counts, key=lambda n: (-(degree[n] + node_counts[n]), n))
    chosen = ranked[:limit]
    chosen_set = set(chosen)
    meta = {
        r["id"]: r for r in conn.execute(f"SELECT * FROM graph_nodes WHERE id IN ({','.join(map(str, chosen)) or '0'})")
    }
    return {
        "focus": focus_id,
        "truncated": len(ranked) > limit,
        "nodes": [
            {"id": n, "label": meta[n]["label"], "kind": meta[n]["kind"], "mentions": node_counts.get(n, 0)}
            for n in chosen
        ],
        "edges": [e for e in edges if e["src"] in chosen_set and e["dst"] in chosen_set],
    }


def node_detail(conn: sqlite3.Connection, actor: Actor, node_id: int, limit: int = 20) -> dict:
    node_counts, edge_counts = _visible(conn, actor)
    if node_id not in node_counts:
        raise NotFound("Concept not found.")
    n = conn.execute("SELECT * FROM graph_nodes WHERE id = ?", (node_id,)).fetchone()
    gens = ",".join(str(g) for g in policy.allowed_generations(conn, actor))
    mentions = []
    for r in conn.execute(
        f"""SELECT m.start_offset, m.end_offset, c.id AS chunk_id, p.ordinal, p.label AS page_label, p.text,
                   r.id AS revision_id, d.id AS document_id, d.display_name
            FROM graph_mentions m JOIN chunks c ON c.id = m.chunk_id JOIN pages p ON p.id = c.page_id
            JOIN revisions r ON r.id = p.revision_id JOIN documents d ON d.id = r.document_id
            WHERE m.node_id = ? AND m.generation_id IN ({gens}) ORDER BY d.display_name, p.ordinal LIMIT ?""",
        (node_id, limit),
    ):
        s, e = r["start_offset"], r["end_offset"]
        lo, hi = max(0, s - 80), min(len(r["text"]), e + 120)
        mentions.append(
            {
                "document_id": r["document_id"],
                "document": r["display_name"],
                "revision_id": r["revision_id"],
                "page": r["ordinal"],
                "page_label": r["page_label"],
                "start": s,
                "end": e,
                "chunk_id": r["chunk_id"],
                "excerpt": ("…" if lo else "") + r["text"][lo:hi] + ("…" if hi < len(r["text"]) else ""),
            }
        )
    neighbours = []
    for e in conn.execute("SELECT * FROM graph_edges WHERE src_id = ? OR dst_id = ?", (node_id, node_id)):
        other = e["dst_id"] if e["src_id"] == node_id else e["src_id"]
        if other not in node_counts or e["status"] == "rejected":
            continue
        if e["method"] == "co-occurrence" and not edge_counts.get(e["id"]):
            continue
        o = conn.execute("SELECT label FROM graph_nodes WHERE id = ?", (other,)).fetchone()
        neighbours.append(
            {
                "edge_id": e["id"],
                "node_id": other,
                "label": o["label"],
                "relation": e["relation"],
                "status": e["status"],
                "method": e["method"],
                "weight": edge_counts.get(e["id"], 0),
            }
        )
    neighbours.sort(key=lambda x: (x["status"] != "confirmed", -x["weight"], x["label"]))
    return {
        "id": node_id,
        "label": n["label"],
        "kind": n["kind"],
        "mentions": mentions,
        "mention_count": node_counts[node_id],
        "neighbours": neighbours,
    }


def review_edge(database: db.Database, actor: Actor, edge_id: int, status: str, note: str = "") -> dict:
    policy.require(actor, "editor")
    if status not in {"confirmed", "rejected", "candidate"}:
        raise ValueError("status must be confirmed, rejected or candidate")
    with database.tx() as conn:
        node_counts, _ = _visible(conn, actor)
        e = conn.execute(
            "SELECT * FROM graph_edges WHERE id = ? AND workspace_id = ?", (edge_id, actor.workspace_id)
        ).fetchone()
        if e is None or e["src_id"] not in node_counts or e["dst_id"] not in node_counts:
            raise NotFound("Relation not found.")
        conn.execute(
            "UPDATE graph_edges SET status = ?, note = ?, reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            (status, note[:500], actor.user_id, db.utcnow(), edge_id),
        )
        db.audit(
            conn,
            "graph.review",
            workspace_id=actor.workspace_id,
            user_id=actor.user_id,
            target=f"edge:{edge_id}",
            detail={"status": status},
        )
    return {"id": edge_id, "status": status}


def add_relation(database: db.Database, actor: Actor, src: int, dst: int, relation: str, note: str = "") -> dict:
    policy.require(actor, "editor")
    if relation not in USER_RELATIONS:
        raise ValueError(f"relation must be one of {', '.join(USER_RELATIONS)}")
    if src == dst:
        raise ValueError("A relation needs two different concepts.")
    with database.tx() as conn:
        node_counts, _ = _visible(conn, actor)
        if src not in node_counts or dst not in node_counts:
            raise NotFound("Concept not found.")
        now = db.utcnow()
        conn.execute(
            """INSERT INTO graph_edges (workspace_id, src_id, dst_id, relation, method, status, note, reviewed_by,
               reviewed_at, created_at) VALUES (?,?,?,?, 'user', 'confirmed', ?,?,?,?)
               ON CONFLICT(workspace_id, src_id, dst_id, relation) DO UPDATE SET status = 'confirmed', note = excluded.note""",
            (actor.workspace_id, src, dst, relation, note[:500], actor.user_id, now, now),
        )
        eid = conn.execute(
            "SELECT id FROM graph_edges WHERE workspace_id = ? AND src_id = ? AND dst_id = ? AND relation = ?",
            (actor.workspace_id, src, dst, relation),
        ).fetchone()[0]
        db.audit(
            conn,
            "graph.relation",
            workspace_id=actor.workspace_id,
            user_id=actor.user_id,
            target=f"edge:{eid}",
            detail={"relation": relation},
        )
    return {"id": eid, "src": src, "dst": dst, "relation": relation, "status": "confirmed", "method": "user"}


def lane(conn: sqlite3.Connection, actor: Actor, query: str, generations: list[int], limit: int = 30) -> list[str]:
    """Graph retrieval lane: chunks that mention concepts named in the query, then their confirmed neighbours."""
    if not generations:
        return []
    terms = set(content_terms(query))
    if not terms:
        return []
    gl = ",".join(str(g) for g in generations)
    nodes = []
    for r in conn.execute(
        f"""SELECT DISTINCT n.id, n.key FROM graph_nodes n JOIN graph_mentions m ON m.node_id = n.id
            WHERE n.workspace_id = ? AND m.generation_id IN ({gl})""",
        (actor.workspace_id,),
    ):
        key_terms = set(content_terms(r["key"]))
        if key_terms and key_terms <= terms:
            nodes.append(r["id"])
    if not nodes:
        return []
    related = set(nodes)
    nl = ",".join(map(str, nodes))
    for r in conn.execute(
        f"""SELECT src_id, dst_id FROM graph_edges WHERE workspace_id = ? AND status = 'confirmed'
            AND (src_id IN ({nl}) OR dst_id IN ({nl}))""",
        (actor.workspace_id,),
    ):
        related.add(r[0])
        related.add(r[1])
    weights = {n: (2 if n in nodes else 1) for n in related}
    score: Counter[str] = Counter()
    rl = ",".join(map(str, related))
    for r in conn.execute(
        f"SELECT node_id, chunk_id FROM graph_mentions WHERE node_id IN ({rl}) AND generation_id IN ({gl})"
    ):
        score[r["chunk_id"]] += weights[r["node_id"]]
    return [cid for cid, _ in score.most_common(limit)]


def rebuild(database: db.Database, workspace_id: int) -> dict:
    """Recompute mentions and candidates from active generations. Reviews of surviving edges are kept."""
    with database.tx() as conn:
        gens = [
            r[0]
            for r in conn.execute(
                """SELECT g.id FROM generations g JOIN revisions r ON r.id = g.revision_id
               JOIN documents d ON d.id = r.document_id WHERE d.workspace_id = ? AND g.state = 'ACTIVE'""",
                (workspace_id,),
            )
        ]
        conn.execute(
            """DELETE FROM graph_mentions WHERE node_id IN
                        (SELECT id FROM graph_nodes WHERE workspace_id = ?)""",
            (workspace_id,),
        )
        conn.execute(
            """DELETE FROM edge_evidence WHERE edge_id IN
                        (SELECT id FROM graph_edges WHERE workspace_id = ?)""",
            (workspace_id,),
        )
        totals = Counter()
        for g in gens:
            totals.update(index_generation(conn, workspace_id, g))
        conn.execute(
            """DELETE FROM graph_edges WHERE workspace_id = ? AND method = 'co-occurrence' AND status = 'candidate'
               AND NOT EXISTS (SELECT 1 FROM edge_evidence ev WHERE ev.edge_id = graph_edges.id)""",
            (workspace_id,),
        )
        conn.execute(
            """DELETE FROM graph_nodes WHERE workspace_id = ?
               AND NOT EXISTS (SELECT 1 FROM graph_mentions m WHERE m.node_id = graph_nodes.id)
               AND NOT EXISTS (SELECT 1 FROM graph_edges e WHERE e.src_id = graph_nodes.id OR e.dst_id = graph_nodes.id)""",
            (workspace_id,),
        )
    return {"generations": len(gens), **totals}
