"""The local accounts database (SQLite): users, sign-in sessions, owners and the security log.

- users: id, username (stored lower-case, unique), password hash, created_at. No email: accounts are a username and a
  password, so there is nothing to verify and no reset email (a forgotten password cannot be recovered)
- sessions: a SHA-256 fingerprint of the sign-in token (the token itself is only ever in the browser's cookie, so a copy
  of this file cannot be used to sign in), the user, and when it expires
- owners (G7): which user owns which report ("report": a research run and its report share one id) or chat ("chat").
  An item with no owner row was made before accounts existed (or while they were off) and belongs to the first account
- security_events: sign-ups, sign-ins, failures, password changes... (G8), never passwords or tokens

One connection per call and a lock around writes: the API serves requests from several threads.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.auth.passwords import DUMMY_HASH, hash_password, verify_password


@dataclass(frozen=True)
class User:
    id: str
    username: str
    created_at: str

    def public(self) -> dict[str, str]:
        return {"id": self.id, "username": self.username, "created_at": self.created_at}


class UsernameTaken(ValueError):
    """An account with this username already exists."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS owners (
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, item_id)
);
CREATE INDEX IF NOT EXISTS owners_user ON owners(user_id, kind);
CREATE TABLE IF NOT EXISTS security_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    event TEXT NOT NULL,
    user_id TEXT,
    ip TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
"""


class AccountStore:
    def __init__(self, path: Path, now: Callable[[], datetime] | None = None) -> None:
        self.path = path
        self._now = now or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)

    # ---- users ----

    def create_user(self, username: str, password: str) -> User:
        user = User(id=uuid.uuid4().hex, username=normal_username(username), created_at=self._stamp())
        with self._lock, self._db() as db:
            try:
                db.execute(
                    "INSERT INTO users (id, username, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (user.id, user.username, hash_password(password), user.created_at),
                )
            except sqlite3.IntegrityError:
                raise UsernameTaken(user.username) from None
        return user

    def authenticate(self, username: str, password: str) -> User | None:
        """The user when the username and password match, else None. An unknown username costs as long as a wrong
        password, so nobody can tell by timing which usernames exist."""
        with self._db() as db:
            row = db.execute(
                "SELECT id, username, created_at, password_hash FROM users WHERE username = ?",
                (normal_username(username),),
            ).fetchone()
        if row is None:
            verify_password(password, DUMMY_HASH)
            return None
        return User(*row[:3]) if verify_password(password, row[3]) else None

    def user(self, user_id: str) -> User | None:
        with self._db() as db:
            row = db.execute("SELECT id, username, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        return User(*row) if row else None

    def count_users(self) -> int:
        with self._db() as db:
            return int(db.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def set_password(self, user_id: str, password: str) -> None:
        with self._lock, self._db() as db:
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))

    def check_password(self, user_id: str, password: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(row) and verify_password(password, row[0])

    def delete_user(self, user_id: str) -> None:
        """The user and everything of theirs in this database (sign-ins and owner records go with it)."""
        with self._lock, self._db() as db:
            db.execute("DELETE FROM users WHERE id = ?", (user_id,))

    # ---- sign-in sessions ----

    def new_session(self, user_id: str, days: float) -> str:
        """A new sign-in token for `user_id` (returned once, for the cookie; only its fingerprint is stored)."""
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock, self._db() as db:
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (now.isoformat(),))  # tidy up old ones
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_fingerprint(token), user_id, now.isoformat(), (now + timedelta(days=days)).isoformat()),
            )
        return token

    def user_for_token(self, token: str | None) -> User | None:
        if not token:
            return None
        with self._db() as db:
            row = db.execute(
                "SELECT u.id, u.username, u.created_at, s.expires_at FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = ?",
                (_fingerprint(token),),
            ).fetchone()
        if row is None or row[3] < self._now().isoformat():
            return None
        return User(*row[:3])

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock, self._db() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (_fingerprint(token),))

    def end_all_sessions(self, user_id: str) -> int:
        """Signs the user out everywhere (G4). Returns how many sign-ins ended."""
        with self._lock, self._db() as db:
            return db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount

    # ---- owners (G7) ----

    def record_owner(self, kind: str, item_id: str, user_id: str) -> None:
        """`user_id` owns the item from now on (an item keeps its first owner)."""
        with self._lock, self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO owners (kind, item_id, user_id, created_at) VALUES (?, ?, ?, ?)",
                (kind, item_id, user_id, self._stamp()),
            )

    def owner_of(self, kind: str, item_id: str) -> str | None:
        """The owner recorded for the item, or None (an item from before accounts: see `first_user_id`)."""
        with self._db() as db:
            row = db.execute("SELECT user_id FROM owners WHERE kind = ? AND item_id = ?", (kind, item_id)).fetchone()
        return str(row[0]) if row else None

    def owned_items(self, kind: str) -> dict[str, str]:
        """Every item of `kind` with a recorded owner: item id -> user id (for filtering lists)."""
        with self._db() as db:
            rows = db.execute("SELECT item_id, user_id FROM owners WHERE kind = ?", (kind,)).fetchall()
        return {str(item): str(user) for item, user in rows}

    def first_user_id(self) -> str | None:
        """The first account created: it owns everything made before accounts existed."""
        with self._db() as db:
            row = db.execute("SELECT id FROM users ORDER BY created_at, rowid LIMIT 1").fetchone()
        return str(row[0]) if row else None

    # ---- security log (G8) ----

    def log_event(self, event: str, user_id: str | None = None, ip: str = "", detail: str = "") -> None:
        with self._lock, self._db() as db:
            db.execute(
                "INSERT INTO security_events (at, event, user_id, ip, detail) VALUES (?, ?, ?, ?, ?)",
                (self._stamp(), event, user_id, ip[:64], detail[:200]),
            )

    def events(self, limit: int = 100) -> list[dict[str, object]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT at, event, user_id, ip, detail FROM security_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(zip(("at", "event", "user_id", "ip", "detail"), row, strict=True)) for row in rows]

    # ---- internals ----

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _stamp(self) -> str:
        return self._now().isoformat(timespec="seconds")


def normal_username(username: str) -> str:
    return username.strip().lower()


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
