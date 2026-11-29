"""The local accounts database (SQLite): users and their sign-in sessions.

- users: id, email (stored lower-case, unique), name, password hash, created_at
- sessions: a SHA-256 fingerprint of the sign-in token (the token itself is only ever in the browser's cookie, so a copy
  of this file cannot be used to sign in), the user, and when it expires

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
    email: str
    name: str
    created_at: str

    def public(self) -> dict[str, str]:
        return {"id": self.id, "email": self.email, "name": self.name, "created_at": self.created_at}


class EmailTaken(ValueError):
    """An account with this email already exists."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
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

    def create_user(self, email: str, name: str, password: str) -> User:
        name = " ".join(name.split())
        user = User(id=uuid.uuid4().hex, email=normal_email(email), name=name, created_at=self._stamp())
        with self._lock, self._db() as db:
            try:
                db.execute(
                    "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user.id, user.email, user.name, hash_password(password), user.created_at),
                )
            except sqlite3.IntegrityError:
                raise EmailTaken(user.email) from None
        return user

    def authenticate(self, email: str, password: str) -> User | None:
        """The user when the email and password match, else None. A wrong email costs as long as a wrong password."""
        with self._db() as db:
            row = db.execute(
                "SELECT id, email, name, created_at, password_hash FROM users WHERE email = ?", (normal_email(email),)
            ).fetchone()
        if row is None:
            verify_password(password, DUMMY_HASH)
            return None
        return User(*row[:4]) if verify_password(password, row[4]) else None

    def user(self, user_id: str) -> User | None:
        with self._db() as db:
            row = db.execute("SELECT id, email, name, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        return User(*row) if row else None

    def count_users(self) -> int:
        with self._db() as db:
            return int(db.execute("SELECT COUNT(*) FROM users").fetchone()[0])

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
                "SELECT u.id, u.email, u.name, u.created_at, s.expires_at FROM sessions s JOIN users u ON u.id = "
                "s.user_id WHERE s.token_hash = ?",
                (_fingerprint(token),),
            ).fetchone()
        if row is None or row[4] < self._now().isoformat():
            return None
        return User(*row[:4])

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock, self._db() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (_fingerprint(token),))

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


def normal_email(email: str) -> str:
    return email.strip().lower()


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
