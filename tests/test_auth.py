"""Accounts: a username and a password (no email). Sign up, sign in and out, password rules, security.

Offline: a temporary accounts database and a fake clock for the wrong-password pause.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.api.main import app
from app.auth.passwords import hash_password, password_problem, verify_password
from app.auth.store import AccountStore

PASSWORD = "correct horse battery"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.now = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
        self.store = AccountStore(tmp_path / "accounts.sqlite", now=lambda: self.now)
        self.clock = Clock()
        self.failed = auth.FailedSignIns(self.clock)


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


@pytest.fixture
def client(env: Env):
    overrides = {auth.get_accounts: lambda: env.store, auth.get_failed_sign_ins: lambda: env.failed}
    app.dependency_overrides.update(overrides)
    with TestClient(app) as test_client:
        yield test_client
    for dependency in overrides:
        app.dependency_overrides.pop(dependency, None)


def sign_up(client: TestClient, username: str = "Asha_Rao", password: str = PASSWORD):
    return client.post("/api/auth/signup", json={"username": username, "password": password})


def sign_in(client: TestClient, username: str = "asha_rao", password: str = PASSWORD, remember: bool = False):
    return client.post("/api/auth/signin", json={"username": username, "password": password, "remember": remember})


# ---- sign up ----


def test_sign_up_creates_the_account_and_signs_in_at_once(client: TestClient) -> None:
    response = sign_up(client)
    assert response.status_code == 201
    user = response.json()["user"]
    assert user["username"] == "asha_rao" and set(user) == {"id", "username", "created_at"}
    cookie = response.headers["set-cookie"]
    assert auth.COOKIE in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert client.get("/api/auth/me").json()["user"]["id"] == user["id"]


def test_a_taken_username_is_refused_whatever_its_capitals(client: TestClient) -> None:
    sign_up(client)
    again = sign_up(client, username="ASHA_rao", password="another fine password")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "E_USERNAME_TAKEN"


@pytest.mark.parametrize("username", ["ab", "a" * 31, "has space", "-starts-with-dash", "émile", "x@y.co"])
def test_bad_usernames_get_a_friendly_error(client: TestClient, username: str) -> None:
    response = sign_up(client, username=username)
    assert response.status_code == 422 and response.json()["detail"]["code"] == "E_INVALID_INPUT"
    assert "username" in response.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("password", "message"),
    [("short", "at least 8"), ("password123", "too easy"), ("aaaaaaaaaa", "too easy"), ("asha_rao2026", "username")],
)
def test_weak_passwords_get_a_plain_reason(client: TestClient, password: str, message: str) -> None:
    response = sign_up(client, password=password)
    assert response.status_code == 422
    assert response.json()["detail"] == {"code": "E_WEAK_PASSWORD", "message": password_problem(password, "asha_rao")}
    assert message in response.json()["detail"]["message"]


def test_passwords_are_stored_only_as_salted_hashes(client: TestClient, env: Env) -> None:
    sign_up(client)
    sign_up(client, username="bilal")
    rows = sqlite3.connect(env.store.path).execute("SELECT password_hash FROM users").fetchall()
    assert all(PASSWORD not in row[0] and row[0].startswith("scrypt$") for row in rows) and rows[0][0] != rows[1][0]


# ---- sign in and out (G4) ----


def test_sign_in_without_remember_me_lasts_until_the_browser_closes(client: TestClient, env: Env) -> None:
    sign_up(client)
    client.cookies.clear()
    response = sign_in(client, username=" ASHA_Rao")
    assert response.status_code == 200 and response.json()["user"]["username"] == "asha_rao"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "max-age" not in cookie.lower()
    env.now += timedelta(hours=24, seconds=1)
    assert client.get("/api/auth/me").status_code == 401, "and at most a day on the server"


def test_remember_me_keeps_the_sign_in_for_30_days(client: TestClient, env: Env) -> None:
    sign_up(client)
    client.cookies.clear()
    assert "max-age=2592000" in sign_in(client, remember=True).headers["set-cookie"].lower()
    env.now += timedelta(days=29)
    assert client.get("/api/auth/me").status_code == 200


def test_sign_out_and_sign_out_everywhere(client: TestClient) -> None:
    sign_up(client)
    laptop = client.cookies.get(auth.COOKIE)
    client.cookies.clear()
    sign_in(client)
    phone = client.cookies.get(auth.COOKIE)
    assert client.post("/api/auth/signout").status_code == 204
    client.cookies.set(auth.COOKIE, phone)
    assert client.get("/api/auth/me").status_code == 401, "a signed-out token cannot be reused"
    client.cookies.set(auth.COOKIE, laptop)
    assert client.post("/api/auth/signout-all").status_code == 204
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/signout-all").json()["detail"]["code"] == "E_UNAUTHORIZED"


def test_a_wrong_password_and_an_unknown_username_get_the_same_reply(client: TestClient) -> None:
    sign_up(client)
    client.cookies.clear()
    wrong, unknown = sign_in(client, password="nope nope nope"), sign_in(client, username="nobody")
    expected = {"detail": {"code": "E_WRONG_SIGN_IN", "message": auth.MESSAGES["E_WRONG_SIGN_IN"]}}
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json() == expected


def test_too_many_wrong_passwords_pause_that_username_for_a_minute(client: TestClient, env: Env) -> None:
    sign_up(client)
    for _ in range(auth.FAILURES_TO_PAUSE):
        sign_in(client, password="wrong password")
    paused = sign_in(client)
    assert paused.status_code == 429 and paused.json()["detail"]["code"] == "E_TOO_MANY_ATTEMPTS"
    assert int(paused.headers["retry-after"]) > 0
    env.clock.now += auth.PAUSE_S + 1
    assert sign_in(client).status_code == 200


def test_me_without_a_cookie_or_with_a_made_up_one(client: TestClient) -> None:
    assert client.get("/api/auth/me").json()["detail"]["code"] == "E_UNAUTHORIZED"
    client.cookies.set(auth.COOKIE, "made-up-token")
    assert client.get("/api/auth/me").status_code == 401


# ---- G8 security ----


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}])
def test_forms_sent_by_another_website_are_blocked(client: TestClient, headers: dict) -> None:
    response = client.post("/api/auth/signup", json={"username": "zed", "password": PASSWORD}, headers=headers)
    assert response.status_code == 403 and response.json()["detail"]["code"] == "E_OTHER_SITE"


@pytest.mark.parametrize("headers", [{"origin": "http://localhost:3000"}, {"sec-fetch-site": "same-origin"}, {}])
def test_our_own_web_app_and_scripts_may_send_forms(client: TestClient, headers: dict) -> None:
    response = client.post("/api/auth/signup", json={"username": "zed", "password": PASSWORD}, headers=headers)
    assert response.status_code == 201


def test_the_security_log_records_events_but_never_passwords(client: TestClient, env: Env) -> None:
    sign_up(client)
    sign_in(client, password="a wrong guess")
    sign_in(client)
    events = [e["event"] for e in env.store.events()]
    assert {"signup", "signin_failed", "signin"} <= set(events)
    dump = str(env.store.events())
    assert PASSWORD not in dump and "a wrong guess" not in dump


def test_no_email_routes_are_left(client: TestClient) -> None:
    gone = ("verify", "resend-verification", "forgot-password", "reset-password")
    for path in (f"/api/auth/{name}" for name in gone):
        assert client.post(path, json={}).status_code in (404, 405), path


# ---- the store and the passwords ----


def test_a_sign_in_expires(tmp_path: Path) -> None:
    now = [datetime(2026, 11, 29, tzinfo=UTC)]
    store = AccountStore(tmp_path / "a.sqlite", now=lambda: now[0])
    user = store.create_user("asha", PASSWORD)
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
