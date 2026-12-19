"""One policy service for every route (plan C001).

Deny by default. A user can see a document when they are a member of its
workspace and either own the workspace (an explicit override) or hold a
grant: ``workspace`` (every member) or ``user:<id>``. Search, the source
viewer, the graph, conversations, study items, jobs and export all call
``allowed_generations`` or ``can_view_document`` here, never their own copy.

Every change to membership, grants or document visibility increments the
workspace's ``security_epoch``. Long operations (answering a question)
record the epoch at the start and re-authorize their evidence if it moved.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from . import db

ROLES = ("viewer", "editor", "owner")
RANK = {r: i for i, r in enumerate(ROLES)}


class Forbidden(Exception):
    """403: the user is in the workspace but their role is too low."""


class NotFound(LookupError):
    """404: the resource does not exist or the user may not know it exists."""


@dataclass(frozen=True)
class Actor:
    user_id: int | None
    username: str
    workspace_id: int
    role: str
    is_system: bool = False

    @classmethod
    def system(cls, workspace_id: int) -> Actor:
        """The local command line acts as the workspace owner."""
        return cls(None, "local-cli", workspace_id, "owner", True)

    @property
    def principal(self) -> str:
        return f"user:{self.user_id}"

    def at_least(self, role: str) -> bool:
        return RANK[self.role] >= RANK[role]


def actor_for(conn: sqlite3.Connection, user_id: int, username: str, workspace_id: int) -> Actor:
    row = conn.execute(
        "SELECT role FROM memberships WHERE workspace_id = ? AND user_id = ?", (workspace_id, user_id)
    ).fetchone()
    if row is None:
        raise NotFound("Workspace not found.")
    return Actor(user_id, username, workspace_id, row["role"])


def require(actor: Actor, role: str) -> None:
    if not actor.at_least(role):
        raise Forbidden(f"This needs the {role} role in this workspace.")


# ------------------------------------------------------------------ epoch
def epoch(conn: sqlite3.Connection, workspace_id: int) -> int:
    row = conn.execute("SELECT security_epoch FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    return int(row[0]) if row else -1


def bump_epoch(conn: sqlite3.Connection, workspace_id: int) -> None:
    conn.execute("UPDATE workspaces SET security_epoch = security_epoch + 1 WHERE id = ?", (workspace_id,))


# ------------------------------------------------------------------ documents
_VISIBLE = """
    d.workspace_id = :ws AND d.deleted_at IS NULL AND (
        :owner = 1
        OR EXISTS (SELECT 1 FROM document_grants g WHERE g.document_id = d.id
                   AND g.principal IN ('workspace', :principal))
    )"""


def _params(actor: Actor) -> dict:
    return {"ws": actor.workspace_id, "owner": 1 if actor.role == "owner" else 0, "principal": actor.principal}


def visible_document_ids(conn: sqlite3.Connection, actor: Actor) -> list[int]:
    return [r[0] for r in conn.execute(f"SELECT d.id FROM documents d WHERE {_VISIBLE}", _params(actor))]


def can_view_document(conn: sqlite3.Connection, actor: Actor, document_id: int) -> bool:
    row = conn.execute(
        f"SELECT 1 FROM documents d WHERE d.id = :doc AND {_VISIBLE}", {**_params(actor), "doc": document_id}
    ).fetchone()
    return row is not None


def require_document(conn: sqlite3.Connection, actor: Actor, document_id: int) -> sqlite3.Row:
    """Returns the document row, or 404 if it is missing, deleted, elsewhere or not granted."""
    row = conn.execute(
        f"SELECT d.* FROM documents d WHERE d.id = :doc AND {_VISIBLE}", {**_params(actor), "doc": document_id}
    ).fetchone()
    if row is None:
        raise NotFound("Document not found.")
    return row


def allowed_generations(
    conn: sqlite3.Connection, actor: Actor, document_ids: list[int] | None = None, mimes: list[str] | None = None
) -> list[int]:
    """Active generations the actor may read, after optional structured filters."""
    sql = f"""SELECT d.active_generation_id FROM documents d
              JOIN generations g ON g.id = d.active_generation_id
              JOIN revisions r ON r.id = g.revision_id
              WHERE g.state = 'ACTIVE' AND {_VISIBLE}"""
    params = _params(actor)
    if document_ids:
        ids = [int(i) for i in document_ids][:500]
        sql += f" AND d.id IN ({','.join(str(i) for i in ids)})"
    if mimes:
        names = {f"m{i}": m for i, m in enumerate(mimes[:20])}
        sql += f" AND r.mime IN ({','.join(':' + k for k in names)})"
        params.update(names)
    return [r[0] for r in conn.execute(sql, params)]


def generation_allowed(conn: sqlite3.Connection, actor: Actor, generation_id: int) -> bool:
    return generation_id in set(allowed_generations(conn, actor))


# ------------------------------------------------------------------ grants
def get_grants(conn: sqlite3.Connection, actor: Actor, document_id: int) -> dict:
    require_document(conn, actor, document_id)
    rows = [r[0] for r in conn.execute("SELECT principal FROM document_grants WHERE document_id = ?", (document_id,))]
    return {
        "document_id": document_id,
        "workspace": "workspace" in rows,
        "users": sorted(int(p.split(":")[1]) for p in rows if p.startswith("user:")),
    }


def set_grants(database: db.Database, actor: Actor, document_id: int, workspace: bool, users: list[int]) -> dict:
    """Owner-only. Replaces the document's grants and bumps the security epoch."""
    require(actor, "owner")
    with database.tx() as conn:
        require_document(conn, actor, document_id)
        members = {
            r[0] for r in conn.execute("SELECT user_id FROM memberships WHERE workspace_id = ?", (actor.workspace_id,))
        }
        bad = [u for u in users if u not in members]
        if bad:
            raise NotFound(f"Users {bad} are not members of this workspace.")
        conn.execute("DELETE FROM document_grants WHERE document_id = ?", (document_id,))
        principals = (["workspace"] if workspace else []) + [f"user:{u}" for u in sorted(set(users))]
        for p in principals:
            conn.execute(
                "INSERT INTO document_grants (document_id, principal, granted_by, created_at) VALUES (?,?,?,?)",
                (document_id, p, actor.user_id, db.utcnow()),
            )
        bump_epoch(conn, actor.workspace_id)
        db.audit(
            conn,
            "document.grants",
            workspace_id=actor.workspace_id,
            user_id=actor.user_id,
            target=f"document:{document_id}",
            detail={"workspace": workspace, "users": len(users)},
        )
    return get_grants(database.conn, actor, document_id)


# ------------------------------------------------------------------ workspaces
def create_workspace(database: db.Database, name: str, owner_id: int | None) -> int:
    name = " ".join(name.split())[:80]
    if not name:
        raise ValueError("A workspace needs a name.")
    with database.tx() as conn:
        if conn.execute("SELECT 1 FROM workspaces WHERE name = ?", (name,)).fetchone():
            raise ValueError(f"A workspace named {name!r} already exists.")
        ws = conn.execute(
            "INSERT INTO workspaces (name, owner_id, created_at) VALUES (?,?,?)", (name, owner_id, db.utcnow())
        ).lastrowid
        if owner_id is not None:
            conn.execute("INSERT INTO memberships (workspace_id, user_id, role) VALUES (?,?, 'owner')", (ws, owner_id))
        db.audit(conn, "workspace.create", workspace_id=ws, user_id=owner_id, target=f"workspace:{ws}")
    return ws


def workspace_by_name(conn: sqlite3.Connection, name: str) -> int | None:
    row = conn.execute("SELECT id FROM workspaces WHERE name = ?", (name,)).fetchone()
    return row[0] if row else None


def workspaces_for(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    return [
        {"id": r["id"], "name": r["name"], "role": r["role"]}
        for r in conn.execute(
            """SELECT w.id, w.name, m.role FROM workspaces w JOIN memberships m ON m.workspace_id = w.id
               WHERE m.user_id = ? ORDER BY w.name""",
            (user_id,),
        )
    ]


def list_members(conn: sqlite3.Connection, actor: Actor) -> list[dict]:
    return [
        {"user_id": r["id"], "username": r["username"], "display_name": r["display_name"], "role": r["role"]}
        for r in conn.execute(
            """SELECT u.id, u.username, u.display_name, m.role FROM memberships m JOIN users u ON u.id = m.user_id
               WHERE m.workspace_id = ? AND u.disabled = 0 ORDER BY u.username""",
            (actor.workspace_id,),
        )
    ]


def set_member(database: db.Database, actor: Actor, user_id: int, role: str | None) -> None:
    """Owner-managed membership. role=None removes the member."""
    require(actor, "owner")
    if role is not None and role not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    with database.tx() as conn:
        if conn.execute("SELECT 1 FROM users WHERE id = ? AND disabled = 0", (user_id,)).fetchone() is None:
            raise NotFound("No such user.")
        if user_id == actor.user_id and role != "owner":
            raise Forbidden("Owners cannot demote or remove themselves.")
        if role is None:
            conn.execute(
                "DELETE FROM memberships WHERE workspace_id = ? AND user_id = ?", (actor.workspace_id, user_id)
            )
            conn.execute(
                """DELETE FROM document_grants WHERE principal = ? AND document_id IN
                   (SELECT id FROM documents WHERE workspace_id = ?)""",
                (f"user:{user_id}", actor.workspace_id),
            )
        else:
            conn.execute(
                """INSERT INTO memberships (workspace_id, user_id, role) VALUES (?,?,?)
                   ON CONFLICT(workspace_id, user_id) DO UPDATE SET role = excluded.role""",
                (actor.workspace_id, user_id, role),
            )
        bump_epoch(conn, actor.workspace_id)
        db.audit(
            conn,
            "workspace.member",
            workspace_id=actor.workspace_id,
            user_id=actor.user_id,
            target=f"user:{user_id}",
            detail={"role": role},
        )
