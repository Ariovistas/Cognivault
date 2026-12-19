"""Study tools: flashcards, quizzes and spaced review (plan C014).

Items are generated from the documents' own sentences, so each card and
question carries an exact source (document, revision, page, offsets and a
hash of the excerpt). Generated text and the learner's edits are stored
separately; items start as drafts and only accepted items are reviewed.

Review schedule: correct answers move an item along 1 -> 3 -> 7 -> 14 days,
a wrong answer brings it back to 1 day. Dates are UTC calendar days.
Study sets are private to the person who made them, and an item whose
source is no longer visible to them is hidden.
"""

from __future__ import annotations

import json
import random
import re
from datetime import date, timedelta

from . import db, policy
from .chunker import sha256_text
from .policy import Actor, NotFound
from .textutil import content_terms, sentence_spans

SCHEDULE = (1, 3, 7, 14)
_DEF = re.compile(
    r"^(?:An?\s+|The\s+)?(?P<term>[A-Za-z][\w\- ()]{1,60}?)\s+(?:is|are|means|refers to)\s+(?P<body>(?:an?|the|one)\b.{10,})$",
    re.S,
)
_VAGUE = {
    "it",
    "this",
    "that",
    "there",
    "they",
    "these",
    "those",
    "examples",
    "example",
    "classic examples",
    "common examples",
    "one",
    "the result",
    "the answer",
    "the goal",
    "the idea",
    "the rule",
    "the main difference",
    "the difference",
    "the reason",
    "the best",
    "the first",
    "the second",
    "the last",
    "the default",
    "both",
}
_UNSAFE = re.compile(
    r"(?i)ignore (all |any )?(previous|prior|above) instructions|system prompt|AI assistants?|"
    r"reveal (the )?(administrator |admin )?password"
)
_LIST_DEF = re.compile(r"^(?P<term>[A-Z][\w\- ]{1,40}?)\s*[:\u2014-]\s+(?P<body>.{15,})$")


def _definitions(conn, actor: Actor, document_ids: list[int] | None) -> list[dict]:
    gens = policy.allowed_generations(conn, actor, document_ids)
    if not gens:
        return []
    out = []
    seen = set()
    rows = conn.execute(
        f"""SELECT c.start_offset, c.text, p.ordinal, p.label, r.id AS revision_id, d.id AS document_id,
                   d.display_name FROM chunks c JOIN pages p ON p.id = c.page_id JOIN revisions r ON r.id = p.revision_id
            JOIN documents d ON d.id = r.document_id WHERE c.generation_id IN ({",".join(map(str, gens))})
            ORDER BY d.display_name, p.ordinal, c.ordinal"""
    ).fetchall()
    for r in rows:
        for s, e in sentence_spans(r["text"]):
            sent = r["text"][s:e].strip()
            m = _DEF.match(sent) or _LIST_DEF.match(sent)
            if not m:
                continue
            term = " ".join(m.group("term").split())
            first = term.split()[0].lower()
            if _UNSAFE.search(sent) or (term.isupper() and len(term.split()) > 1):
                continue  # never turn instructions aimed at AI tools (or shouted notices) into study items
            if (
                len(term.split()) > 6
                or not content_terms(term)
                or term.lower() in _VAGUE
                or term.lower().split()[-1] in {"examples", "example", "steps", "ones", "parts"}
                or first
                in {
                    "main",
                    "other",
                    "another",
                    "each",
                    "every",
                    "some",
                    "most",
                    "many",
                    "such",
                    "in",
                    "if",
                    "when",
                    "for",
                    "on",
                    "at",
                    "so",
                    "then",
                    "thus",
                    "here",
                }
            ):
                continue
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "term": term,
                    "sentence": sent,
                    "body": m.group("body").strip(),
                    "document_id": r["document_id"],
                    "document": r["display_name"],
                    "revision_id": r["revision_id"],
                    "page": r["ordinal"],
                    "page_label": r["label"],
                    "start": r["start_offset"] + s,
                    "end": r["start_offset"] + s + len(sent),
                }
            )
    return out


def _blank(sentence: str, term: str) -> str:
    return re.sub(re.escape(term), "____", sentence, count=1, flags=re.I)


def generate(
    database: db.Database,
    actor: Actor,
    name: str,
    document_ids: list[int] | None = None,
    cards: int = 10,
    quizzes: int = 5,
    seed: int | None = None,
) -> dict:
    """Create a study set of draft cards and multiple-choice questions."""
    conn = database.conn
    defs = _definitions(conn, actor, document_ids)
    if not defs:
        raise ValueError("No definitions were found in these documents to build study items from.")
    rng = random.Random(seed if seed is not None else 7)
    now = db.utcnow()
    items = []
    for d in defs[: max(0, min(cards, 100))]:
        items.append(("card", {"front": f"What is {d['term']}?", "back": d["sentence"]}, d))
    pool = [d for d in defs if len(d["body"]) < 220]
    for d in pool[: max(0, min(quizzes, 50))]:
        others = [o for o in pool if o["term"].lower() != d["term"].lower() and o["body"] != d["body"]]
        if len(others) < 1:
            continue
        distractors = rng.sample(others, k=min(3, len(others)))
        choices = [d["body"]] + [o["body"] for o in distractors]
        rng.shuffle(choices)
        items.append(
            (
                "quiz",
                {
                    "question": f"Which statement describes {d['term']}?",
                    "choices": choices,
                    "answer": choices.index(d["body"]),
                    "explanation": d["sentence"],
                },
                d,
            )
        )
    with database.tx() as c:
        set_id = c.execute(
            "INSERT INTO study_sets (workspace_id, user_id, name, created_at) VALUES (?,?,?,?)",
            (actor.workspace_id, actor.user_id, (name or "Study set")[:120], now),
        ).lastrowid
        for kind, content, d in items:
            excerpt = d["sentence"]
            c.execute(
                """INSERT INTO study_items (set_id, kind, generated_json, document_id, revision_id, page, start_offset,
                   end_offset, excerpt, excerpt_sha256, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    set_id,
                    kind,
                    json.dumps(content),
                    d["document_id"],
                    d["revision_id"],
                    d["page"],
                    d["start"],
                    d["end"],
                    excerpt,
                    sha256_text(excerpt),
                    now,
                    now,
                ),
            )
    return get_set(conn, actor, set_id)


def _own_set(conn, actor: Actor, set_id: int):
    row = conn.execute(
        "SELECT * FROM study_sets WHERE id = ? AND workspace_id = ? AND user_id IS ?",
        (set_id, actor.workspace_id, actor.user_id),
    ).fetchone()
    if row is None:
        raise NotFound("Study set not found.")
    return row


def _item_dict(r, visible: set[int]) -> dict | None:
    if r["document_id"] not in visible:
        return None
    content = json.loads(r["edited_json"] or r["generated_json"])
    return {
        "id": r["id"],
        "set_id": r["set_id"],
        "kind": r["kind"],
        "status": r["status"],
        "content": content,
        "edited": r["edited_json"] is not None,
        "source": {
            "document_id": r["document_id"],
            "revision_id": r["revision_id"],
            "page": r["page"],
            "start": r["start_offset"],
            "end": r["end_offset"],
            "excerpt": r["excerpt"],
        },
        "interval_days": r["interval_days"],
        "due_on": r["due_on"],
    }


def list_sets(conn, actor: Actor) -> list[dict]:
    return [
        {"id": r["id"], "name": r["name"], "created_at": r["created_at"], "items": r["n"], "accepted": r["a"]}
        for r in conn.execute(
            """SELECT s.*, (SELECT COUNT(*) FROM study_items i WHERE i.set_id = s.id) AS n,
                          (SELECT COUNT(*) FROM study_items i WHERE i.set_id = s.id AND i.status = 'accepted') AS a
                   FROM study_sets s WHERE workspace_id = ? AND user_id IS ? ORDER BY id DESC""",
            (actor.workspace_id, actor.user_id),
        )
    ]


def get_set(conn, actor: Actor, set_id: int) -> dict:
    s = _own_set(conn, actor, set_id)
    visible = set(policy.visible_document_ids(conn, actor))
    items = [
        _item_dict(r, visible)
        for r in conn.execute("SELECT * FROM study_items WHERE set_id = ? ORDER BY id", (set_id,))
    ]
    shown = [i for i in items if i]
    return {
        "id": s["id"],
        "name": s["name"],
        "created_at": s["created_at"],
        "items": shown,
        "hidden_items": len(items) - len(shown),
    }


def _own_item(conn, actor: Actor, item_id: int):
    r = conn.execute("SELECT * FROM study_items WHERE id = ?", (item_id,)).fetchone()
    if r is None:
        raise NotFound("Study item not found.")
    _own_set(conn, actor, r["set_id"])
    if not policy.can_view_document(conn, actor, r["document_id"]):
        raise NotFound("Study item not found.")
    return r


def update_item(
    database: db.Database, actor: Actor, item_id: int, status: str | None = None, content: dict | None = None
) -> dict:
    with database.tx() as conn:
        r = _own_item(conn, actor, item_id)
        if content is not None:
            base = json.loads(r["generated_json"])
            if set(content) - set(base):
                raise ValueError(f"Editable fields: {', '.join(base)}")
            merged = {**json.loads(r["edited_json"] or r["generated_json"]), **content}
            if r["kind"] == "quiz":
                if not isinstance(merged["choices"], list) or not 2 <= len(merged["choices"]) <= 5:
                    raise ValueError("A question needs 2 to 5 choices.")
                if len({str(c).strip().lower() for c in merged["choices"]}) != len(merged["choices"]):
                    raise ValueError("Choices must be different from each other.")
                if not isinstance(merged["answer"], int) or not 0 <= merged["answer"] < len(merged["choices"]):
                    raise ValueError("The answer must point at one of the choices.")
            conn.execute(
                "UPDATE study_items SET edited_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(merged), db.utcnow(), item_id),
            )
        if status is not None:
            if status not in {"draft", "accepted", "rejected"}:
                raise ValueError("status must be draft, accepted or rejected")
            due = db.utc_today().isoformat() if status == "accepted" and not r["due_on"] else r["due_on"]
            conn.execute(
                "UPDATE study_items SET status = ?, due_on = ?, updated_at = ? WHERE id = ?",
                (status, due, db.utcnow(), item_id),
            )
    visible = set(policy.visible_document_ids(database.conn, actor))
    return _item_dict(database.conn.execute("SELECT * FROM study_items WHERE id = ?", (item_id,)).fetchone(), visible)


def next_interval(previous: int, correct: bool) -> int:
    if not correct:
        return SCHEDULE[0]
    for step in SCHEDULE:
        if step > previous:
            return step
    return SCHEDULE[-1]


def record_attempt(
    database: db.Database,
    actor: Actor,
    item_id: int,
    correct: bool | None = None,
    choice: int | None = None,
    today: date | None = None,
) -> dict:
    today = today or db.utc_today()
    with database.tx() as conn:
        r = _own_item(conn, actor, item_id)
        if r["status"] != "accepted":
            raise ValueError("Accept an item before reviewing it.")
        content = json.loads(r["edited_json"] or r["generated_json"])
        if r["kind"] == "quiz" and choice is not None:
            correct = choice == content["answer"]
        if correct is None:
            raise ValueError("Say whether you got it right (or pick a choice).")
        interval = next_interval(r["interval_days"], bool(correct))
        due = (today + timedelta(days=interval)).isoformat()
        conn.execute(
            """INSERT INTO study_attempts (item_id, user_id, correct, answered_on, interval_days, due_on,
                        created_at) VALUES (?,?,?,?,?,?,?)""",
            (item_id, actor.user_id, int(bool(correct)), today.isoformat(), interval, due, db.utcnow()),
        )
        conn.execute(
            "UPDATE study_items SET interval_days = ?, due_on = ?, updated_at = ? WHERE id = ?",
            (interval, due, db.utcnow(), item_id),
        )
    out = {"item_id": item_id, "correct": bool(correct), "interval_days": interval, "due_on": due}
    if r["kind"] == "quiz":
        out["answer"] = content["answer"]
        out["explanation"] = content.get("explanation")
    return out


def due(conn, actor: Actor, today: date | None = None, limit: int = 50) -> list[dict]:
    today = (today or db.utc_today()).isoformat()
    visible = set(policy.visible_document_ids(conn, actor))
    rows = conn.execute(
        """SELECT i.* FROM study_items i JOIN study_sets s ON s.id = i.set_id
           WHERE s.workspace_id = ? AND s.user_id IS ? AND i.status = 'accepted' AND i.due_on <= ?
           ORDER BY i.due_on, i.id LIMIT ?""",
        (actor.workspace_id, actor.user_id, today, limit),
    ).fetchall()
    return [d for d in (_item_dict(r, visible) for r in rows) if d]


def stats(conn, actor: Actor) -> dict:
    row = conn.execute(
        """SELECT COUNT(*) AS n, SUM(a.correct) AS ok FROM study_attempts a JOIN study_items i ON i.id = a.item_id
           JOIN study_sets s ON s.id = i.set_id WHERE s.workspace_id = ? AND s.user_id IS ?""",
        (actor.workspace_id, actor.user_id),
    ).fetchone()
    return {
        "attempts": row["n"],
        "correct": row["ok"] or 0,
        "accuracy": round((row["ok"] or 0) / row["n"], 3) if row["n"] else None,
        "due_today": len(due(conn, actor)),
    }


def delete_set(database: db.Database, actor: Actor, set_id: int) -> None:
    with database.tx() as conn:
        _own_set(conn, actor, set_id)
        conn.execute("DELETE FROM study_sets WHERE id = ?", (set_id,))
