"""Accounts, Step 1: sign up, sign in, sign out, "who am I". Offline: a temporary accounts database, a fake clock."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.api.main import app
from app.auth.passwords import hash_password, verify_password
from app.auth.store import AccountStore

PASSWORD = "correct horse battery"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(tmp_path: Path) -> AccountStore:
    return AccountStore(tmp_path / "accounts.sqlite")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(store: AccountStore, clock: Clock):
    app.dependency_overrides[auth.get_accounts] = lambda: store
    app.dependency_overrides[auth.get_failed_sign_ins] = lambda: failed
    failed = auth.FailedSignIns(clock)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.pop(auth.get_accounts, None)
    app.dependency_overrides.pop(auth.get_failed_sign_ins, None)


def sign_up(client: TestClient, email: str = "Asha@Example.com", password: str = PASSWORD):
    return client.post("/api/auth/signup", json={"email": email, "name": "  Asha  Rao ", "password": password})


# ---- sign up ----


def test_sign_up_creates_the_account_signs_in_and_never_returns_the_password(client: TestClient) -> None:
    response = sign_up(client)
    assert response.status_code == 201
    user = response.json()["user"]
    assert user["email"] == "asha@example.com" and user["name"] == "Asha Rao" and set(user) == {
        "id", "email", "name", "created_at",
    }  # fmt: skip
    cookie = response.headers["set-cookie"]
    assert auth.COOKIE in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert client.get("/api/auth/me").json()["user"]["id"] == user["id"]


def test_the_same_email_twice_is_refused_whatever_its_capitals(client: TestClient) -> None:
    sign_up(client)
    again = sign_up(client, email="ASHA@example.com ")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "E_EMAIL_TAKEN"


@pytest.mark.parametrize(
    ("body", "field"),
    [({"email": "a@b.co", "name": "A", "password": "short"}, "password"),
     ({"email": "not-an-email", "name": "A", "password": PASSWORD}, "email"),
     ({"email": "a@b.co", "name": "   ", "password": PASSWORD}, "name"),
     ({"email": "a@b.co", "name": "A", "password": "x" * 201}, "password")],
)  # fmt: skip
def test_bad_sign_up_details_get_a_friendly_error(client: TestClient, body: dict, field: str) -> None:
    response = client.post("/api/auth/signup", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "E_INVALID_INPUT" and field in response.json()["detail"]["message"]


def test_passwords_are_stored_only_as_salted_hashes(client: TestClient, store: AccountStore) -> None:
    sign_up(client)
    sign_up(client, email="other@example.com")
    rows = sqlite3.connect(store.path).execute("SELECT password_hash FROM users").fetchall()
    assert all(PASSWORD not in row[0] and row[0].startswith("scrypt$") for row in rows)
    assert rows[0][0] != rows[1][0], "the same password gets a different hash (random salt)"


# ---- sign in and out ----


def test_sign_in_with_the_right_password_and_sign_out(client: TestClient) -> None:
    sign_up(client)
    client.cookies.clear()
    assert client.get("/api/auth/me").status_code == 401
    signed_in = client.post("/api/auth/signin", json={"email": " ASHA@example.com", "password": PASSWORD})
    assert signed_in.status_code == 200 and signed_in.json()["user"]["email"] == "asha@example.com"
    token = client.cookies.get(auth.COOKIE)
    assert client.post("/api/auth/signout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    client.cookies.set(auth.COOKIE, token)
    assert client.get("/api/auth/me").status_code == 401, "a signed-out token cannot be reused"


def test_a_wrong_password_and_an_unknown_email_get_the_same_reply(client: TestClient) -> None:
    sign_up(client)
    wrong = client.post("/api/auth/signin", json={"email": "asha@example.com", "password": "nope nope nope"})
    unknown = client.post("/api/auth/signin", json={"email": "nobody@example.com", "password": PASSWORD})
    assert wrong.status_code == unknown.status_code == 401
    expected = {"detail": {"code": "E_WRONG_SIGN_IN", "message": auth.MESSAGES["E_WRONG_SIGN_IN"]}}
    assert wrong.json() == unknown.json() == expected


def test_too_many_wrong_passwords_pause_that_email_for_a_minute(client: TestClient, clock: Clock) -> None:
    sign_up(client)
    for _ in range(auth.FAILURES_TO_PAUSE):
        client.post("/api/auth/signin", json={"email": "asha@example.com", "password": "wrong password"})
    paused = client.post("/api/auth/signin", json={"email": "asha@example.com", "password": PASSWORD})
    assert paused.status_code == 429 and paused.json()["detail"]["code"] == "E_TOO_MANY_ATTEMPTS"
    assert int(paused.headers["retry-after"]) > 0
    clock.now += auth.PAUSE_S + 1
    assert client.post("/api/auth/signin", json={"email": "asha@example.com", "password": PASSWORD}).status_code == 200


def test_me_without_a_cookie_or_with_a_made_up_one(client: TestClient) -> None:
    assert client.get("/api/auth/me").json()["detail"]["code"] == "E_UNAUTHORIZED"
    client.cookies.set(auth.COOKIE, "made-up-token")
    assert client.get("/api/auth/me").status_code == 401


# ---- the store and the passwords ----


def test_a_sign_in_expires(tmp_path: Path) -> None:
    now = [datetime(2026, 11, 29, tzinfo=UTC)]
    store = AccountStore(tmp_path / "a.sqlite", now=lambda: now[0])
    user = store.create_user("a@b.co", "A", PASSWORD)
    token = store.new_session(user.id, days=7)
    assert store.user_for_token(token) == user
    now[0] += timedelta(days=7, seconds=1)
    assert store.user_for_token(token) is None


def test_password_checks() -> None:
    stored = hash_password(PASSWORD)
    assert verify_password(PASSWORD, stored) and not verify_password(PASSWORD + "x", stored)
    assert not verify_password(PASSWORD, "not a hash") and not verify_password(PASSWORD, "bcrypt$1$2$3$x$y")


def test_existing_routes_are_unchanged(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
