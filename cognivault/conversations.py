"""Conversations with memory (plan C013).

A follow-up question ("and how is it different from a queue?") is rewritten
into a standalone retrieval query using only the person's own earlier
questions, never earlier answers, so a wrong answer cannot snowball.

Every turn records what it depended on (documents, generations, chunks).
When a conversation is opened again, a turn whose sources are no longer
visible to the reader (deleted, or access removed) is hidden instead of
replayed. Conversations are private to the person who started them.
"""

from __future__ import annotations

import json
import re

from . import db, policy
from .answer import answer
from .policy import Actor, NotFound
from .textutil import content_terms

_FOLLOW_UP = re.compile(
    r"\b(it|its|they|them|their|this|that|these|those|he|she|one|ones|same|above|previous|"
    r"also|instead|compared|difference|differ|versus|vs)\b",
    re.I,
)


def rewrite_query(question: str, previous_questions: list[str]) -> str:
    """Add the subject of earlier questions to a short or pronoun-heavy follow-up."""
    if not previous_questions:
        return question
    terms = content_terms(question)
    # A question that names its own subject stands alone ("What is the capital of France?").
    # Only pronoun-style follow-ups or one-word questions ("and queues?") borrow earlier terms.
    if len(terms) >= 2 and not _FOLLOW_UP.search(question):
        return question
    carry: list[str] = []
    for prev in reversed(previous_questions[-3:]):
        for t in content_terms(prev):
            if t not in terms and t not in carry:
                carry.append(t)
        if carry:
            break
    if not carry:
        return question
    return f"{question} ({' '.join(carry[:6])})"


def _own(conn, actor: Actor, conversation_id: int):
    row = conn.execute(
        "SELECT * FROM conversations WHERE id = ? AND workspace_id = ? AND user_id IS ?",
        (conversation_id, actor.workspace_id, actor.user_id),
    ).fetchone()
    if row is None:
        raise NotFound("Conversation not found.")
    return row


def create(database: db.Database, actor: Actor, title: str = "") -> dict:
    now = db.utcnow()
    with database.tx() as conn:
        cid = conn.execute(
            "INSERT INTO conversations (workspace_id, user_id, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (actor.workspace_id, actor.user_id, (title or "New conversation")[:120], now, now),
        ).lastrowid
    return {"id": cid, "title": (title or "New conversation")[:120], "created_at": now, "turns": []}


def list_for(conn, actor: Actor) -> list[dict]:
    return [
        {"id": r["id"], "title": r["title"], "updated_at": r["updated_at"], "turns": r["n"]}
        for r in conn.execute(
            """SELECT c.*, (SELECT COUNT(*) FROM turns t WHERE t.conversation_id = c.id) AS n FROM conversations c
                   WHERE workspace_id = ? AND user_id IS ? ORDER BY updated_at DESC, id DESC""",
            (actor.workspace_id, actor.user_id),
        )
    ]


def get(conn, actor: Actor, conversation_id: int) -> dict:
    conv = _own(conn, actor, conversation_id)
    visible = set(policy.visible_document_ids(conn, actor))
    turns = []
    for t in conn.execute("SELECT * FROM turns WHERE conversation_id = ? ORDER BY seq", (conversation_id,)):
        deps = json.loads(t["dependencies_json"] or "{}")
        hidden = None
        if t["redacted"]:
            hidden = "A source of this answer was deleted, so it was removed."
        elif any(d not in visible for d in deps.get("documents", [])):
            hidden = "A source of this answer is no longer available to you."
        item = {
            "id": t["id"],
            "seq": t["seq"],
            "question": None if t["redacted"] else t["question"],
            "retrieval_query": None if hidden else t["retrieval_query"],
            "status": t["status"],
            "generator": t["generator"],
            "feedback": t["feedback"],
            "created_at": t["created_at"],
            "hidden": hidden,
        }
        if not hidden:
            item["result"] = json.loads(t["answer_json"])
        turns.append(item)
    return {"id": conv["id"], "title": conv["title"], "created_at": conv["created_at"], "turns": turns}


def ask(
    vault,
    actor: Actor,
    conversation_id: int,
    question: str,
    mode: str = "hybrid",
    document_ids=None,
    use_graph: bool = False,
    generator: str | None = None,
    searcher=None,
) -> dict:
    conn = vault.conn
    _own(conn, actor, conversation_id)
    prev = [
        r[0]
        for r in conn.execute(
            "SELECT question FROM turns WHERE conversation_id = ? AND redacted = 0 ORDER BY seq", (conversation_id,)
        )
    ]
    rq = rewrite_query(question, prev)
    result = answer(
        vault,
        actor,
        question,
        mode=mode,
        document_ids=document_ids,
        retrieval_query=rq if rq != question else None,
        use_graph=use_graph,
        generator=generator,
        searcher=searcher,
    )
    deps = {
        "documents": sorted({e["document_id"] for e in result["evidence"]}),
        "generations": sorted({e["generation_id"] for e in result["evidence"]}),
        "chunks": sorted({c for e in result["evidence"] for c in e["chunk_ids"]}),
    }
    now = db.utcnow()
    with vault.write_lock, vault.db.tx() as c:
        seq = (
            c.execute("SELECT MAX(seq) FROM turns WHERE conversation_id = ?", (conversation_id,)).fetchone()[0] or 0
        ) + 1
        tid = c.execute(
            """INSERT INTO turns (conversation_id, seq, question, retrieval_query, status, answer_json,
               dependencies_json, generator, document_ids, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                conversation_id,
                seq,
                question,
                rq,
                result["status"],
                json.dumps(result),
                json.dumps(deps),
                result["generator"],
                ",".join(map(str, document_ids or [])),
                now,
            ),
        ).lastrowid
        title_row = c.execute("SELECT title FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        title = title_row[0] if title_row[0] != "New conversation" else question[:80]
        c.execute("UPDATE conversations SET updated_at = ?, title = ? WHERE id = ?", (now, title, conversation_id))
    result["turn_id"] = tid
    result["seq"] = seq
    return result


def feedback(database: db.Database, actor: Actor, turn_id: int, value: int, note: str = "") -> dict:
    if value not in (-1, 0, 1):
        raise ValueError("feedback must be -1, 0 or 1")
    with database.tx() as conn:
        row = conn.execute("SELECT conversation_id FROM turns WHERE id = ?", (turn_id,)).fetchone()
        if row is None:
            raise NotFound("Answer not found.")
        _own(conn, actor, row[0])
        conn.execute(
            "UPDATE turns SET feedback = ?, feedback_note = ? WHERE id = ?",
            (value or None, note[:500] or None, turn_id),
        )
    return {"turn_id": turn_id, "feedback": value or None}


def delete(database: db.Database, actor: Actor, conversation_id: int) -> None:
    with database.tx() as conn:
        _own(conn, actor, conversation_id)
        conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
