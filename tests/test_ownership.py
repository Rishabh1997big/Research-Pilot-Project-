"""Accounts, Phase B (G7): reports and chats belong to their owner.

With ACCOUNTS_REQUIRED on: signed-out requests get 401; another person's report, run or chat answers 404 (the same as a
missing id); lists show only your own; items made before accounts belong to the first account. With it off (the
default) nothing changes and the accounts database is never opened. Offline: a temporary accounts database, a fake
research runner, the chatbot's temporary data folder (tests/conftest.py).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.research import errors
from app.api import auth
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.chatbot.kb.schema import parse_report
from app.config import settings

REPORT_FILE = Path("eval/fixtures/reports/synthetic-ev-2w.json")


class FakeRunner:
    """Just enough of ResearchRunner for the routes: start, list, status."""

    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}

    def start(self, topic: str, options: object = None, idempotency_key: str | None = None) -> dict:
        run_id = uuid.uuid4().hex[:12]
        self.runs[run_id] = {"run_id": run_id, "topic": topic, "status": "planning",
                             "created_at": "2026-11-29T10:00:00", "updated_at": "2026-11-29T10:00:00"}  # fmt: skip
        return self.runs[run_id]

    def list(self) -> list[dict]:
        return list(self.runs.values())

    def status(self, run_id: str) -> dict:
        if run_id not in self.runs:
            raise errors.ResearchError(errors.E_RUN_NOT_FOUND)
        return {k: self.runs[run_id][k] for k in ("run_id", "topic", "status")}


class People:
    def __init__(self, store: AccountStore) -> None:
        self.store = store
        self.a = store.create_user("a@example.com", "Asha", "correct horse battery", verified=True)
        self.b = store.create_user("b@example.com", "Bilal", "another fine password", verified=True)

    def cookie(self, user) -> dict[str, str]:
        return {auth.COOKIE: self.store.new_session(user.id, 1)}


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def store(tmp_path: Path) -> AccountStore:
    return AccountStore(tmp_path / "accounts.sqlite")


@pytest.fixture
def client(store: AccountStore, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch):
    app.dependency_overrides[auth.get_accounts] = lambda: store
    app.dependency_overrides[get_runner] = lambda: runner
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.pop(auth.get_accounts, None)
    app.dependency_overrides.pop(get_runner, None)


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "accounts_required", True)


def as_(client: TestClient, cookies: dict[str, str]) -> TestClient:
    client.cookies.clear()
    client.cookies.update(cookies)
    return client


def save_report(report_id: str) -> None:
    data = json.loads(REPORT_FILE.read_text())
    data["report_id"] = report_id
    app.state.report_registry.save(parse_report(data))


# ---- switch off: exactly as before ----


def test_with_accounts_off_nothing_needs_an_account_and_the_accounts_database_is_never_opened(runner) -> None:
    def must_not_open():
        raise AssertionError("the accounts database was opened with accounts off")

    app.dependency_overrides[auth.get_accounts] = must_not_open
    app.dependency_overrides[get_runner] = lambda: runner
    try:
        with TestClient(app) as client:
            run_id = client.post("/api/research", json={"topic": "Electric scooters"}).json()["run_id"]
            assert client.get(f"/api/research/{run_id}").status_code == 200
            assert run_id in [r["run_id"] for r in client.get("/api/research").json()]
            session = client.post("/api/sessions", json={"title": "t"}).json()["id"]
            assert client.get(f"/api/sessions/{session}").status_code == 200
            assert client.get("/api/reports").status_code == 200
    finally:
        app.dependency_overrides.pop(auth.get_accounts, None)
        app.dependency_overrides.pop(get_runner, None)


# ---- switch on ----


@pytest.mark.parametrize("path", ["/api/research", "/api/sessions", "/api/reports", "/api/documents"])
def test_signed_out_requests_must_sign_in_first(client: TestClient, on: None, path: str) -> None:
    client.cookies.clear()
    response = client.get(path)
    assert response.status_code == 401 and response.json()["detail"]["code"] == "E_UNAUTHORIZED"


def test_account_routes_and_health_stay_open(client: TestClient, on: None) -> None:
    client.cookies.clear()
    assert client.get("/health").status_code == 200
    assert client.post("/api/auth/forgot-password", json={"email": "x@example.com"}).status_code == 202


def test_a_research_run_belongs_to_its_creator(client: TestClient, store: AccountStore, on: None) -> None:
    people = People(store)
    run_id = as_(client, people.cookie(people.a)).post("/api/research", json={"topic": "Solar"}).json()["run_id"]
    assert client.get(f"/api/research/{run_id}").status_code == 200
    assert [r["run_id"] for r in client.get("/api/research").json()] == [run_id]
    as_(client, people.cookie(people.b))
    other = client.get(f"/api/research/{run_id}")
    missing = client.get("/api/research/does-not-exist")
    assert other.status_code == missing.status_code == 404
    assert other.json() == missing.json(), "someone else's run looks exactly like a missing one"
    assert client.get("/api/research").json() == []
    for path in ("/events", "/report", "/cancel", "/resume", "/kb"):
        method = client.get if path in ("/events", "/report") else client.post
        assert method(f"/api/research/{run_id}{path}").status_code == 404, path


def test_a_chat_belongs_to_its_creator_and_cannot_be_read_or_used_by_others(
    client: TestClient, store: AccountStore, on: None
) -> None:
    people = People(store)
    session = as_(client, people.cookie(people.a)).post("/api/sessions", json={"title": "mine"}).json()["id"]
    assert client.get(f"/api/sessions/{session}").status_code == 200
    assert session in [s["id"] for s in client.get("/api/sessions").json()]
    as_(client, people.cookie(people.b))
    assert client.get(f"/api/sessions/{session}").json()["detail"]["code"] == "E_SESSION_NOT_FOUND"
    assert client.post(f"/api/sessions/{session}/messages", json={"content": "hi"}).status_code == 404
    assert client.patch(f"/api/sessions/{session}", json={"title": "stolen"}).status_code == 404
    assert client.delete(f"/api/sessions/{session}").status_code == 404
    assert session not in [s["id"] for s in client.get("/api/sessions").json()]


def test_nobody_can_chat_about_someone_elses_report(client: TestClient, store: AccountStore, on: None) -> None:
    people = People(store)
    report_id = f"rep-{uuid.uuid4().hex[:8]}"
    save_report(report_id)
    store.record_owner("report", report_id, people.a.id)
    as_(client, people.cookie(people.b))
    refused = client.post("/api/sessions", json={"report_id": report_id})
    assert refused.status_code == 404 and refused.json()["detail"]["code"] == "E_REPORT_NOT_FOUND"
    assert client.get(f"/api/reports/{report_id}").status_code == 404
    assert report_id not in [r["report_id"] for r in client.get("/api/reports").json()]
    as_(client, people.cookie(people.a))
    assert client.post("/api/sessions", json={"report_id": report_id}).status_code == 201
    assert report_id in [r["report_id"] for r in client.get("/api/reports").json()]


def test_items_from_before_accounts_belong_to_the_first_account(
    client: TestClient, store: AccountStore, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.cookies.clear()
    old_session = client.post("/api/sessions", json={"title": "made before accounts"}).json()["id"]
    old_run = client.post("/api/research", json={"topic": "Made before accounts"}).json()["run_id"]
    monkeypatch.setattr(settings, "accounts_required", True)
    people = People(store)  # Asha is created first
    as_(client, people.cookie(people.a))
    assert client.get(f"/api/sessions/{old_session}").status_code == 200
    assert client.get(f"/api/research/{old_run}").status_code == 200
    as_(client, people.cookie(people.b))
    assert client.get(f"/api/sessions/{old_session}").status_code == 404
    assert client.get(f"/api/research/{old_run}").status_code == 404


def test_an_expired_or_signed_out_cookie_is_refused(client: TestClient, store: AccountStore, on: None) -> None:
    people = People(store)
    cookie = people.cookie(people.a)
    store.end_all_sessions(people.a.id)
    assert as_(client, cookie).get("/api/sessions").status_code == 401
