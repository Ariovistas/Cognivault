"""Local accounts and sessions (plan C001).

* Passwords: scrypt (memory-hard, Python standard library) with a random salt.
  The plan names Argon2id; scrypt keeps the install free of native extras
  while giving the same property (memory-hard, per-user salt). The stored
  format is versioned, so a later Argon2id hasher can verify old hashes.
* Sessions: a random opaque token in an HttpOnly cookie. The database keeps
  only its SHA-256 digest, so a copy of the database cannot be replayed.
* CSRF: every session has its own random token that write requests must echo
  in the ``X-CSRF-Token`` header.
* Throttling: five failed logins for one user name in five minutes locks
  further attempts for the rest of that window.
* Bootstrap: the first owner is created with a one-time code printed by the
  server (and written to ``bootstrap-code.txt`` in the data folder, mode 0600).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import db

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,31}$")
MIN_PASSWORD = 10


class AuthError(Exception):
    """Wrong credentials, expired session or disabled account."""


class Throttled(Exception):
    pass


class InvalidInput(ValueError):
    pass


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str
    is_admin: bool

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "display_name": self.display_name, "is_admin": self.is_admin}


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(digest))
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), digest)


# Equalise timing when the user name does not exist.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-password")


def check_new_password(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise InvalidInput(f"Passwords need at least {MIN_PASSWORD} characters.")
    if len(password) > 256:
        raise InvalidInput("Passwords can be at most 256 characters.")


def normalize_username(username: str) -> str:
    name = username.strip().lower()
    if not USERNAME_RE.match(name):
        raise InvalidInput("User names are 2-32 characters: letters, digits, dot, dash or underscore.")
    return name


# ------------------------------------------------------------------ users
def _row_user(row: sqlite3.Row) -> User:
    return User(row["id"], row["username"], row["display_name"], bool(row["is_admin"]))


def create_user(
    database: db.Database, username: str, password: str, display_name: str = "", is_admin: bool = False
) -> User:
    name = normalize_username(username)
    check_new_password(password)
    with database.tx() as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (name,)).fetchone():
            raise InvalidInput(f"The user name {name!r} is taken.")
        uid = conn.execute(
            "INSERT INTO users (username, display_name, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
            (name, (display_name or name).strip()[:80], hash_password(password), int(is_admin), db.utcnow()),
        ).lastrowid
        db.audit(conn, "user.create", user_id=uid, target=f"user:{uid}")
    return get_user(database.conn, uid)


def get_user(conn: sqlite3.Connection, user_id: int) -> User:
    row = conn.execute("SELECT * FROM users WHERE id = ? AND disabled = 0", (user_id,)).fetchone()
    if row is None:
        raise AuthError("Unknown or disabled user.")
    return _row_user(row)


def find_user(conn: sqlite3.Connection, username: str) -> User | None:
    row = conn.execute(
        "SELECT * FROM users WHERE username = ? AND disabled = 0", (username.strip().lower(),)
    ).fetchone()
    return _row_user(row) if row else None


def list_users(conn: sqlite3.Connection) -> list[dict]:
    return [
        {
            "id": r["id"],
            "username": r["username"],
            "display_name": r["display_name"],
            "is_admin": bool(r["is_admin"]),
            "disabled": bool(r["disabled"]),
            "created_at": r["created_at"],
        }
        for r in conn.execute("SELECT * FROM users ORDER BY username")
    ]


def set_disabled(database: db.Database, user_id: int, disabled: bool) -> None:
    """Disabling an account revokes all of its sessions at once."""
    with database.tx() as conn:
        n = conn.execute("UPDATE users SET disabled = ? WHERE id = ?", (int(disabled), user_id)).rowcount
        if not n:
            raise InvalidInput("No such user.")
        if disabled:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            for (ws,) in conn.execute("SELECT workspace_id FROM memberships WHERE user_id = ?", (user_id,)).fetchall():
                conn.execute("UPDATE workspaces SET security_epoch = security_epoch + 1 WHERE id = ?", (ws,))
        db.audit(conn, "user.disable" if disabled else "user.enable", user_id=user_id, target=f"user:{user_id}")


def user_count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


# ------------------------------------------------------------------ throttling
class LoginThrottle:
    def __init__(self, limit: int = 5, window_s: float = 300.0):
        self.limit, self.window = limit, window_s
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._fails.get(key, []) if now - t < self.window]
            self._fails[key] = recent
            if len(recent) >= self.limit:
                raise Throttled("Too many failed sign-in attempts. Try again in a few minutes.")

    def fail(self, key: str) -> None:
        with self._lock:
            self._fails.setdefault(key, []).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


# ------------------------------------------------------------------ sessions
def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(
    database: db.Database, username: str, password: str, throttle: LoginThrottle, hours: int = 12
) -> tuple[str, str, User]:
    """Returns (session token, csrf token, user). Rotates: every login is a new session."""
    key = username.strip().lower()[:64]
    throttle.check(key)
    row = database.conn.execute("SELECT * FROM users WHERE username = ?", (key,)).fetchone()
    ok = verify_password(password, row["password_hash"] if row else _DUMMY_HASH)
    if not row or not ok or row["disabled"]:
        throttle.fail(key)
        raise AuthError("Wrong user name or password.")
    throttle.reset(key)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    with database.tx() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (db.utcnow(),))
        conn.execute(
            "INSERT INTO sessions (token_sha256, user_id, csrf_token, created_at, expires_at) VALUES (?,?,?,?,?)",
            (_digest(token), row["id"], csrf, db.utcnow(), db.utc_in(hours * 3600)),
        )
        db.audit(conn, "session.login", user_id=row["id"])
    return token, csrf, _row_user(row)


def session_user(conn: sqlite3.Connection, token: str | None) -> tuple[User, str]:
    """Returns (user, csrf token) for a live session."""
    if not token or len(token) > 200:
        raise AuthError("Not signed in.")
    row = conn.execute(
        """SELECT s.csrf_token, s.expires_at, u.* FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_sha256 = ?""",
        (_digest(token),),
    ).fetchone()
    if row is None or row["disabled"] or row["expires_at"] < db.utcnow():
        raise AuthError("Your session has ended. Please sign in again.")
    return _row_user(row), row["csrf_token"]


def logout(database: db.Database, token: str | None) -> None:
    if token:
        with database.tx() as conn:
            conn.execute("DELETE FROM sessions WHERE token_sha256 = ?", (_digest(token),))


# ------------------------------------------------------------------ bootstrap
def bootstrap_code_path(data_dir: Path) -> Path:
    return Path(data_dir) / "bootstrap-code.txt"


def ensure_bootstrap_code(data_dir: Path) -> str:
    """Create (once) the one-time code needed to create the first owner."""
    path = bootstrap_code_path(data_dir)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    code = "-".join(secrets.token_hex(3) for _ in range(3))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(code + "\n")
    return code


def consume_bootstrap_code(data_dir: Path, code: str) -> bool:
    path = bootstrap_code_path(data_dir)
    if not path.exists():
        return False
    expected = path.read_text(encoding="utf-8").strip()
    if not hmac.compare_digest(expected.encode(), code.strip().encode()):
        return False
    path.unlink(missing_ok=True)
    return True
