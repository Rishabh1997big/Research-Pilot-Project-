"""The local accounts database (SQLite): users, sign-in sessions, emailed links and the security log.

- users: id, email (stored lower-case, unique), name, password hash, created_at, verified_at (empty until the email
  is verified: such an account cannot sign in, G3)
- sessions: a SHA-256 fingerprint of the sign-in token (the token itself is only ever in the browser's cookie, so a copy
  of this file cannot be used to sign in), the user, and when it expires
- links: emailed verification and password-reset links, also stored as fingerprints; single use, with an expiry
- security_events: sign-ups, sign-ins, failures, resets... (G8), never passwords or tokens
- owners (G7): which user owns which report ("report": a research run and its report share one id) or chat ("chat").
  An item with no owner row was made before accounts existed (or while they were off) and belongs to the first account

A database made by an earlier version is upgraded in place (missing columns and tables are added).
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
from typing import Literal

from app.auth.passwords import DUMMY_HASH, hash_password, verify_password

LinkPurpose = Literal["verify", "reset"]


@dataclass(frozen=True)
class User:
    id: str
    email: str
    name: str
    created_at: str
    verified: bool = False

    def public(self) -> dict[str, object]:
        return {"id": self.id, "email": self.email, "name": self.name, "created_at": self.created_at,
                "verified": self.verified}  # fmt: skip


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
CREATE TABLE IF NOT EXISTS links (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
CREATE INDEX IF NOT EXISTS links_user ON links(user_id, purpose);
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
_USER_COLUMNS = "id, email, name, created_at, verified_at IS NOT NULL"


class AccountStore:
    def __init__(self, path: Path, now: Callable[[], datetime] | None = None) -> None:
        self.path = path
        self._now = now or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.executescript(_SCHEMA)
            columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
            if "verified_at" not in columns:  # a database from Step 1
                db.execute("ALTER TABLE users ADD COLUMN verified_at TEXT")

    # ---- users ----

    def create_user(self, email: str, name: str, password: str, verified: bool = False) -> User:
        name = " ".join(name.split())
        email, stamp = normal_email(email), self._stamp()
        user = User(id=uuid.uuid4().hex, email=email, name=name, created_at=stamp, verified=verified)
        with self._lock, self._db() as db:
            try:
                db.execute(
                    "INSERT INTO users (id, email, name, password_hash, created_at, verified_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (user.id, user.email, user.name, hash_password(password), user.created_at,
                     user.created_at if verified else None),
                )  # fmt: skip
            except sqlite3.IntegrityError:
                raise EmailTaken(user.email) from None
        return user

    def authenticate(self, email: str, password: str) -> User | None:
        """The user when the email and password match (verified or not), else None. A wrong email costs as long as a
        wrong password, so nobody can tell by timing which emails have accounts."""
        with self._db() as db:
            row = db.execute(
                f"SELECT {_USER_COLUMNS}, password_hash FROM users WHERE email = ?", (normal_email(email),)
            ).fetchone()
        if row is None:
            verify_password(password, DUMMY_HASH)
            return None
        return _user(row[:5]) if verify_password(password, row[5]) else None

    def user(self, user_id: str) -> User | None:
        with self._db() as db:
            row = db.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE id = ?", (user_id,)).fetchone()
        return _user(row) if row else None

    def user_by_email(self, email: str) -> User | None:
        with self._db() as db:
            row = db.execute(f"SELECT {_USER_COLUMNS} FROM users WHERE email = ?", (normal_email(email),)).fetchone()
        return _user(row) if row else None

    def count_users(self) -> int:
        with self._db() as db:
            return int(db.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def mark_verified(self, user_id: str) -> None:
        with self._lock, self._db() as db:
            db.execute("UPDATE users SET verified_at = COALESCE(verified_at, ?) WHERE id = ?", (self._stamp(), user_id))

    def set_password(self, user_id: str, password: str) -> None:
        with self._lock, self._db() as db:
            db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user_id))

    def set_name(self, user_id: str, name: str) -> None:
        with self._lock, self._db() as db:
            db.execute("UPDATE users SET name = ? WHERE id = ?", (" ".join(name.split()), user_id))

    def check_password(self, user_id: str, password: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
        return bool(row) and verify_password(password, row[0])

    def delete_user(self, user_id: str) -> None:
        """The user and everything of theirs in this database (sessions and links go with it)."""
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
                "SELECT u.id, u.email, u.name, u.created_at, u.verified_at IS NOT NULL, s.expires_at FROM sessions s "
                "JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (_fingerprint(token),),
            ).fetchone()
        if row is None or row[5] < self._now().isoformat():
            return None
        return _user(row[:5])

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock, self._db() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (_fingerprint(token),))

    def end_all_sessions(self, user_id: str) -> int:
        """Signs the user out everywhere (G4). Returns how many sign-ins ended."""
        with self._lock, self._db() as db:
            return db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount

    # ---- emailed links (verification, password reset) ----

    def new_link(self, user_id: str, purpose: LinkPurpose, hours: float) -> str:
        """A new single-use link token; earlier unused links of the same purpose stop working."""
        token = secrets.token_urlsafe(32)
        now = self._now()
        with self._lock, self._db() as db:
            db.execute("DELETE FROM links WHERE user_id = ? AND purpose = ? AND used_at IS NULL", (user_id, purpose))
            db.execute(
                "INSERT INTO links (token_hash, user_id, purpose, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (_fingerprint(token), user_id, purpose, now.isoformat(), (now + timedelta(hours=hours)).isoformat()),
            )
        return token

    def peek_link(self, token: str, purpose: LinkPurpose) -> str | None:
        """The user id when `token` is a valid, unused, unexpired link of `purpose`, without using it up."""
        with self._db() as db:
            row = db.execute(
                "SELECT user_id, expires_at, used_at FROM links WHERE token_hash = ? AND purpose = ?",
                (_fingerprint(token), purpose),
            ).fetchone()
        if row is None or row[2] is not None or row[1] < self._now().isoformat():
            return None
        return str(row[0])

    def use_link(self, token: str, purpose: LinkPurpose) -> str | None:
        """The user id when `token` is a valid, unused, unexpired link of `purpose` (it is then used up); else None."""
        now = self._now().isoformat()
        with self._lock, self._db() as db:
            row = db.execute(
                "SELECT user_id, expires_at, used_at FROM links WHERE token_hash = ? AND purpose = ?",
                (_fingerprint(token), purpose),
            ).fetchone()
            if row is None or row[2] is not None or row[1] < now:
                return None
            db.execute("UPDATE links SET used_at = ? WHERE token_hash = ?", (now, _fingerprint(token)))
        return str(row[0])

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


def normal_email(email: str) -> str:
    return email.strip().lower()


def _user(row: tuple) -> User:
    return User(id=row[0], email=row[1], name=row[2], created_at=row[3], verified=bool(row[4]))


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
