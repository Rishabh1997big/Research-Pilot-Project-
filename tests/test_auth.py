"""Accounts, Phase A (G2-G5, G8, G10): sign up, email verification, sign in and out, forgot password, security.

Offline: a temporary accounts database, the test mailbox (emails kept in memory and written to a temp folder), a fake
clock for the sign-in pause and the email limit.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import auth
from app.api.main import app
from app.auth.mailer import Mailer
from app.auth.passwords import hash_password, password_problem, verify_password
from app.auth.store import AccountStore
from app.config import Settings

PASSWORD = "correct horse battery"
EMAIL = "asha@example.com"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.now = datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
        self.store = AccountStore(tmp_path / "accounts.sqlite", now=lambda: self.now)
        self.mailer = Mailer(Settings(_env_file=None, mail_outbox=tmp_path / "outbox", smtp_host=""))
        self.clock = Clock()
        self.failed = auth.FailedSignIns(self.clock)
        self.limit = auth.MailLimit(self.clock)

    def last_link(self, kind: str) -> str:
        """The token of the newest emailed link of `kind` ("verify" or "reset-password")."""
        for mail in reversed(self.mailer.sent):
            match = re.search(rf"/{kind}\?token=([\w-]+)", mail.text)
            if match:
                return match.group(1)
        raise AssertionError(f"no {kind} link was emailed")


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


@pytest.fixture
def client(env: Env):
    overrides = {auth.get_accounts: lambda: env.store, auth.get_mailer: lambda: env.mailer,
                 auth.get_failed_sign_ins: lambda: env.failed, auth.get_mail_limit: lambda: env.limit}  # fmt: skip
    app.dependency_overrides.update(overrides)
    with TestClient(app) as test_client:
        yield test_client
    for dependency in overrides:
        app.dependency_overrides.pop(dependency, None)


def sign_up(client: TestClient, email: str = "Asha@Example.com", password: str = PASSWORD, name: str = "  Asha  Rao "):
    return client.post("/api/auth/signup", json={"email": email, "name": name, "password": password})


def verified_account(client: TestClient, env: Env, email: str = EMAIL) -> dict:
    sign_up(client, email=email)
    user = client.post("/api/auth/verify", json={"token": env.last_link("verify")}).json()["user"]
    client.cookies.clear()
    return user


def sign_in(client: TestClient, email: str = EMAIL, password: str = PASSWORD, remember: bool = False):
    return client.post("/api/auth/signin", json={"email": email, "password": password, "remember": remember})


# ---- G2 sign up and G3 verification ----


def test_sign_up_sends_a_verification_link_and_does_not_sign_in_yet(client: TestClient, env: Env) -> None:
    response = sign_up(client)
    assert response.status_code == 202 and response.json()["status"] == "check_email"
    assert "set-cookie" not in response.headers, "the account works only after verifying"
    mail = env.mailer.sent[-1]
    assert mail.to == EMAIL and "Confirm" in mail.subject and "/verify?token=" in mail.text and "24 hours" in mail.text
    assert sign_in(client).json()["detail"]["code"] == "E_NOT_VERIFIED"


def test_the_verification_link_signs_in_once_and_then_stops_working(client: TestClient, env: Env) -> None:
    sign_up(client)
    token = env.last_link("verify")
    verified = client.post("/api/auth/verify", json={"token": token})
    assert verified.status_code == 200 and verified.json()["user"]["verified"] is True
    assert verified.json()["user"]["name"] == "Asha Rao" and auth.COOKIE in verified.headers["set-cookie"]
    assert client.get("/api/auth/me").json()["user"]["email"] == EMAIL
    again = client.post("/api/auth/verify", json={"token": token})
    assert again.status_code == 400 and again.json()["detail"]["code"] == "E_LINK_INVALID"


def test_an_expired_verification_link_is_refused_and_a_new_one_can_be_asked_for(client: TestClient, env: Env) -> None:
    sign_up(client)
    old = env.last_link("verify")
    env.now += timedelta(hours=24, seconds=1)
    assert client.post("/api/auth/verify", json={"token": old}).status_code == 400
    assert client.post("/api/auth/resend-verification", json={"email": EMAIL}).status_code == 202
    new = env.last_link("verify")
    assert new != old and client.post("/api/auth/verify", json={"token": new}).status_code == 200


def test_signing_up_again_with_a_used_email_says_the_same_and_tells_the_owner(client: TestClient, env: Env) -> None:
    first = verified_account(client, env)
    again = sign_up(client, email="ASHA@example.com ", password="another fine password", name="Intruder")
    assert again.status_code == 202 and again.json() == sign_up(client, email="new@example.com").json()
    notice = [m for m in env.mailer.sent if m.to == EMAIL][-1]
    assert notice.subject == "Someone tried to sign up with your email"
    assert sign_in(client).json()["user"]["id"] == first["id"], "the existing account and its password are unchanged"
    assert env.store.count_users() == 2


def test_signing_up_again_before_verifying_sends_a_new_verification_link(client: TestClient, env: Env) -> None:
    sign_up(client)
    first = env.last_link("verify")
    sign_up(client)
    assert env.last_link("verify") != first
    assert client.post("/api/auth/verify", json={"token": first}).status_code == 400, "the older link stops working"


@pytest.mark.parametrize(
    ("password", "email", "message"),
    [("short", EMAIL, "at least 8"), ("password123", EMAIL, "too easy"), ("aaaaaaaaaa", EMAIL, "too easy"),
     ("asha12345678", EMAIL, "email address"), ("x" * 201, EMAIL, None)],
)  # fmt: skip
def test_weak_passwords_get_a_plain_reason(client: TestClient, password: str, email: str, message: str | None) -> None:
    response = sign_up(client, email=email, password=password)
    assert response.status_code == 422
    if message:
        assert response.json()["detail"] == {"code": "E_WEAK_PASSWORD", "message": password_problem(password, email)}
        assert message in response.json()["detail"]["message"]


@pytest.mark.parametrize("body", [{"email": "not-an-email", "name": "A", "password": PASSWORD},
                                  {"email": "a@b.co", "name": "   ", "password": PASSWORD}])  # fmt: skip
def test_bad_sign_up_details_get_a_friendly_error(client: TestClient, body: dict) -> None:
    response = client.post("/api/auth/signup", json=body)
    assert response.status_code == 422 and response.json()["detail"]["code"] == "E_INVALID_INPUT"


def test_passwords_are_stored_only_as_salted_hashes(client: TestClient, env: Env) -> None:
    sign_up(client)
    sign_up(client, email="other@example.com")
    rows = sqlite3.connect(env.store.path).execute("SELECT password_hash FROM users").fetchall()
    assert all(PASSWORD not in row[0] and row[0].startswith("scrypt$") for row in rows) and rows[0][0] != rows[1][0]


# ---- G4 sign in and out ----


def test_sign_in_without_remember_me_lasts_until_the_browser_closes(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    cookie = sign_in(client, email=" ASHA@example.com").headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower() and "max-age" not in cookie.lower()
    env.now += timedelta(hours=24, seconds=1)
    assert client.get("/api/auth/me").status_code == 401, "and at most a day on the server"


def test_remember_me_keeps_the_sign_in_for_30_days(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    cookie = sign_in(client, remember=True).headers["set-cookie"]
    assert "max-age=2592000" in cookie.lower()
    env.now += timedelta(days=29)
    assert client.get("/api/auth/me").status_code == 200


def test_sign_out_and_sign_out_everywhere(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    sign_in(client)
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


def test_a_wrong_password_and_an_unknown_email_get_the_same_reply(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    wrong, unknown = sign_in(client, password="nope nope nope"), sign_in(client, email="nobody@example.com")
    expected = {"detail": {"code": "E_WRONG_SIGN_IN", "message": auth.MESSAGES["E_WRONG_SIGN_IN"]}}
    assert wrong.status_code == unknown.status_code == 401 and wrong.json() == unknown.json() == expected


def test_too_many_wrong_passwords_pause_that_email_for_a_minute(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    for _ in range(auth.FAILURES_TO_PAUSE):
        sign_in(client, password="wrong password")
    paused = sign_in(client)
    assert paused.status_code == 429 and paused.json()["detail"]["code"] == "E_TOO_MANY_ATTEMPTS"
    assert int(paused.headers["retry-after"]) > 0
    env.clock.now += auth.PAUSE_S + 1
    assert sign_in(client).status_code == 200


# ---- G5 forgot password ----


def test_forgot_password_resets_signs_out_everywhere_and_signs_in(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    sign_in(client)
    old_session = client.cookies.get(auth.COOKIE)
    client.cookies.clear()
    assert client.post("/api/auth/forgot-password", json={"email": EMAIL}).status_code == 202
    token = env.last_link("reset-password")
    assert "1 hour" in env.mailer.sent[-1].text
    reset = client.post("/api/auth/reset-password", json={"token": token, "password": "a brand new secret"})
    assert reset.status_code == 200 and auth.COOKIE in reset.headers["set-cookie"]
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, old_session)
    assert client.get("/api/auth/me").status_code == 401, "every earlier sign-in ended"
    client.cookies.clear()
    assert sign_in(client).status_code == 401 and sign_in(client, password="a brand new secret").status_code == 200
    again = client.post("/api/auth/reset-password", json={"token": token, "password": "yet another secret"})
    assert again.json()["detail"]["code"] == "E_LINK_INVALID", "a reset link works once"


def test_a_rejected_new_password_does_not_use_up_the_reset_link(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    client.post("/api/auth/forgot-password", json={"email": EMAIL})
    token = env.last_link("reset-password")
    weak = client.post("/api/auth/reset-password", json={"token": token, "password": "asha-secret-1"})
    assert weak.json()["detail"]["code"] == "E_WEAK_PASSWORD"
    good = client.post("/api/auth/reset-password", json={"token": token, "password": "a good new one"})
    assert good.status_code == 200


def test_a_reset_link_expires_after_an_hour(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    client.post("/api/auth/forgot-password", json={"email": EMAIL})
    env.now += timedelta(hours=1, seconds=1)
    body = {"token": env.last_link("reset-password"), "password": "x new pass"}
    reset = client.post("/api/auth/reset-password", json=body)
    assert reset.status_code == 400


def test_forgot_password_says_the_same_for_unknown_emails_and_sends_nothing(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    sent = len(env.mailer.sent)
    known = client.post("/api/auth/forgot-password", json={"email": EMAIL})
    unknown = client.post("/api/auth/forgot-password", json={"email": "nobody@example.com"})
    assert known.json() == unknown.json() and known.status_code == unknown.status_code == 202
    assert len(env.mailer.sent) == sent + 1 and env.mailer.sent[-1].to == EMAIL


# ---- G8 security ----


def test_at_most_three_account_emails_per_hour_per_address(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    sent = len(env.mailer.sent)
    for _ in range(5):
        assert client.post("/api/auth/forgot-password", json={"email": EMAIL}).status_code == 202
    assert len(env.mailer.sent) == sent + auth.MAILS_PER_HOUR
    env.clock.now += 3601
    client.post("/api/auth/forgot-password", json={"email": EMAIL})
    assert len(env.mailer.sent) == sent + auth.MAILS_PER_HOUR + 1


@pytest.mark.parametrize("headers", [{"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}])
def test_forms_sent_by_another_website_are_blocked(client: TestClient, headers: dict) -> None:
    response = client.post("/api/auth/signup", json={"email": "a@b.co", "name": "A", "password": PASSWORD},
                           headers=headers)  # fmt: skip
    assert response.status_code == 403 and response.json()["detail"]["code"] == "E_OTHER_SITE"


@pytest.mark.parametrize("headers", [{"origin": "http://localhost:3000"}, {"sec-fetch-site": "same-origin"}, {}])
def test_our_own_web_app_and_scripts_may_send_forms(client: TestClient, headers: dict) -> None:
    body = {"email": "z@b.co", "name": "Z", "password": PASSWORD}
    assert client.post("/api/auth/signup", json=body, headers=headers).status_code == 202


def test_the_security_log_records_events_but_never_passwords_or_links(client: TestClient, env: Env) -> None:
    verified_account(client, env)
    sign_in(client, password="a wrong guess")
    sign_in(client)
    client.post("/api/auth/forgot-password", json={"email": EMAIL})
    events = [e["event"] for e in env.store.events()]
    assert {"signup", "verified", "signin_failed", "signin", "reset_requested"} <= set(events)
    dump = str(env.store.events())
    assert PASSWORD not in dump and "a wrong guess" not in dump and env.last_link("reset-password") not in dump


# ---- the store, the mailbox and the passwords ----


def test_a_database_from_step_1_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
                      "password_hash TEXT NOT NULL, created_at TEXT NOT NULL);")  # fmt: skip
    old.execute("INSERT INTO users VALUES ('u1', 'a@b.co', 'A', ?, '2026-11-29')", (hash_password(PASSWORD),))
    old.commit()
    old.close()
    store = AccountStore(path)
    user = store.authenticate("a@b.co", PASSWORD)
    assert user is not None and user.verified is False


def test_the_test_mailbox_writes_each_email_as_a_file(tmp_path: Path) -> None:
    mailer = Mailer(Settings(_env_file=None, mail_outbox=tmp_path / "outbox", smtp_host=""))
    assert mailer.send(EMAIL, "Confirm your ResearchPilot account", "Open http://x/verify?token=abc")
    files = list((tmp_path / "outbox").glob("*.eml"))
    assert len(files) == 1 and "token=abc" in files[0].read_text()


def test_a_failing_mail_server_never_fails_the_request(tmp_path: Path) -> None:
    mailer = Mailer(Settings(_env_file=None, smtp_host="127.0.0.1", smtp_port=9, mail_outbox=tmp_path))
    assert mailer.send(EMAIL, "Hi", "text") is False


def test_password_checks() -> None:
    stored = hash_password(PASSWORD)
    assert verify_password(PASSWORD, stored) and not verify_password(PASSWORD + "x", stored)
    assert not verify_password(PASSWORD, "not a hash") and not verify_password(PASSWORD, "bcrypt$1$2$3$x$y")


def test_existing_routes_are_unchanged(client: TestClient) -> None:
    assert client.get("/health").json()["status"] == "ok"
