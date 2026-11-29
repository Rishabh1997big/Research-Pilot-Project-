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


# Passwords that are guessed first (from published lists of the most common passwords); all at least 8 characters.
COMMON = frozenset(
    "password password1 password123 12345678 123456789 1234567890 qwertyuiop qwerty123 iloveyou 11111111 00000000 "
    "abc12345 abcd1234 football baseball welcome welcome1 sunshine princess dragon123 monkey123 letmein1 trustno1 "
    "superman starwars computer michelle jennifer whatever passw0rd p@ssw0rd 1q2w3e4r 1qaz2wsx zaq12wsx qazwsxedc "
    "asdfghjkl 987654321 88888888 12341234 123123123 changeme admin123 administrator internet".split()
)


def password_problem(password: str, email: str = "") -> str | None:
    """Why `password` cannot be used, in plain words, or None when it is fine (G2)."""
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(password) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    if not password.strip():
        return "The password cannot be only spaces."
    lowered = password.lower()
    if lowered in COMMON or len(set(lowered)) <= 2:
        return "This password is too easy to guess. Choose a less common one."
    local = email.strip().lower().split("@")[0]
    if email and (lowered == email.strip().lower() or (len(local) >= 4 and local in lowered)):
        return "The password cannot contain your email address."
    return None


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
