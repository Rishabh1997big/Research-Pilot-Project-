"""Passwords are stored only as scrypt hashes with a random salt per password, never as text.

Format: "scrypt$<n>$<r>$<p>$<salt, base64>$<hash, base64>", so the cost can be raised later and old hashes still check.
scrypt is in Python's standard library (no extra package); n=2**14, r=8, p=1 is the commonly recommended setting for
interactive sign-in (about 50 ms per check).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

N, R, P = 2**14, 8, 1
SALT_BYTES = 16
KEY_BYTES = 32
MAX_MEMORY = 64 * 1024 * 1024

MIN_LENGTH = 8
MAX_LENGTH = 200  # a cap stops someone sending a megabyte "password" to slow the server down


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    key = _scrypt(password, salt, N, R, P)
    return f"scrypt${N}${R}${P}${_b64(salt)}${_b64(key)}"


def verify_password(password: str, stored: str) -> bool:
    """True when `password` matches `stored`; False for a wrong password or a malformed hash (never raises)."""
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(key)
        actual = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=MAX_MEMORY, dklen=KEY_BYTES)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# Checked when the email is unknown, so a wrong email takes as long as a wrong password (no account guessing by time).
DUMMY_HASH = hash_password(secrets.token_hex(16))
