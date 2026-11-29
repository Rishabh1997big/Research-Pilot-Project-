"""Accounts, Phase C (G9): change name and password, "My reports & chats", delete the account and its data.

Offline: a temporary accounts database, a fake research runner, the chatbot's temporary data folder, and a stand-in
for the knowledge base's vector store.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api import account, auth
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.chatbot.kb.schema import parse_report
from app.chatbot.storage.json_store import SessionNotFoundError
from app.config import settings

PASSWORD = "correct horse battery"
REPORT_FILE = Path("eval/fixtures/reports/synthetic-ev-2w.json")


class FakeRunner:
    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.deleted: list[str] = []

    def start(self, topic: str, options: object = None, idempotency_key: str | None = None) -> dict:
        run_id = uuid.uuid4().hex[:12]
        self.runs[run_id] = {"run_id": run_id, "topic": topic, "status": "completed",
                             "created_at": f"2026-11-29T10:00:{len(self.runs):02d}", "updated_at": "x"}  # fmt: skip
        return self.runs[run_id]

    def list(self) -> list[dict]:
        return sorted(self.runs.values(), key=lambda r: r["created_at"], reverse=True)

    def status(self, run_id: str) -> dict:
        return {k: self.runs[run_id][k] for k in ("run_id", "topic", "status")}

    def delete(self, run_id: str) -> bool:
        self.deleted.append(run_id)
        return self.runs.pop(run_id, None) is not None


class FakeVectorStore:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def count(self, where: dict) -> int:
        return 1

    def delete_where(self, where: dict) -> int:
        self.deleted.append(where["report_id"])
        return 1


@pytest.fixture
def store(tmp_path: Path) -> AccountStore:
    return AccountStore(tmp_path / "accounts.sqlite")


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def vectors(monkeypatch: pytest.MonkeyPatch) -> FakeVectorStore:
    fake = FakeVectorStore()
    monkeypatch.setattr(account, "get_components", lambda request: SimpleNamespace(store=fake))
    return fake


@pytest.fixture
def client(store: AccountStore, runner: FakeRunner):
    app.dependency_overrides[auth.get_accounts] = lambda: store
    app.dependency_overrides[auth.get_failed_sign_ins] = lambda: auth.FailedSignIns()
    app.dependency_overrides[get_runner] = lambda: runner
    with TestClient(app) as test_client:
        yield test_client
    for dependency in (auth.get_accounts, auth.get_failed_sign_ins, get_runner):
        app.dependency_overrides.pop(dependency, None)


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "accounts_required", True)


def person(client: TestClient, store: AccountStore, email: str = "asha@example.com", name: str = "Asha"):
    user = store.create_user(email, name, PASSWORD, verified=True)
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, store.new_session(user.id, 1))
    return user


# ---- name and password ----


def test_change_the_name(client: TestClient, store: AccountStore) -> None:
    person(client, store)
    renamed = client.patch("/api/auth/me", json={"name": "  Asha   Rao "})
    assert renamed.status_code == 200 and renamed.json()["user"]["name"] == "Asha Rao"
    assert client.get("/api/auth/me").json()["user"]["name"] == "Asha Rao"
    assert client.patch("/api/auth/me", json={"name": "   "}).status_code == 422


def test_change_the_password_needs_the_current_one_and_signs_out_other_devices(
    client: TestClient, store: AccountStore
) -> None:
    user = person(client, store)
    other_device = store.new_session(user.id, 1)
    wrong = client.post("/api/auth/change-password", json={"current_password": "not it at all", "new_password": "x"})
    assert wrong.status_code == 401 and wrong.json()["detail"]["code"] == "E_WRONG_PASSWORD"
    weak = client.post("/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "password1"})
    assert weak.json()["detail"]["code"] == "E_WEAK_PASSWORD"
    body = {"current_password": PASSWORD, "new_password": "a new good one"}
    done = client.post("/api/auth/change-password", json=body)
    assert done.status_code == 200 and auth.COOKIE in done.headers["set-cookie"]
    assert client.get("/api/auth/me").status_code == 200, "this device stays signed in"
    assert store.user_for_token(other_device) is None, "other devices are signed out"
    assert store.authenticate(user.email, "a new good one") is not None
    assert store.authenticate(user.email, PASSWORD) is None


def test_name_and_password_changes_need_a_sign_in(client: TestClient) -> None:
    client.cookies.clear()
    assert client.patch("/api/auth/me", json={"name": "X"}).status_code == 401
    body = {"current_password": "a", "new_password": "b"}
    assert client.post("/api/auth/change-password", json=body).status_code == 401


def test_the_accounts_switch_is_public(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    client.cookies.clear()
    assert client.get("/api/auth/config").json() == {"accounts_required": False}
    monkeypatch.setattr(settings, "accounts_required", True)
    assert client.get("/api/auth/config").json() == {"accounts_required": True}


# ---- my reports & chats ----


def test_the_library_lists_your_reports_newest_first_with_their_chats(
    client: TestClient, store: AccountStore, on: None
) -> None:
    person(client, store)
    first = client.post("/api/research", json={"topic": "Solar panels"}).json()["run_id"]
    second = client.post("/api/research", json={"topic": "Wind turbines"}).json()["run_id"]
    data = json.loads(REPORT_FILE.read_text())
    data["report_id"] = second
    app.state.report_registry.save(parse_report(data))
    chat = client.post("/api/sessions", json={"report_id": second}).json()["id"]
    plain = client.post("/api/sessions", json={"title": "plain chat"}).json()["id"]
    library = client.get("/api/account/library").json()
    assert [r["run_id"] for r in library["reports"]] == [second, first]
    assert library["reports"][0]["in_chat"] is True and [c["id"] for c in library["reports"][0]["chats"]] == [chat]
    assert plain in [c["id"] for c in library["other_chats"]]
    person(client, store, email="bilal@example.com", name="Bilal")
    assert client.get("/api/account/library").json() == {"reports": [], "other_chats": []}


# ---- delete the account ----


def test_deleting_the_account_needs_the_password_and_removes_its_reports_and_chats(
    client: TestClient, store: AccountStore, runner: FakeRunner, vectors: FakeVectorStore, on: None
) -> None:
    store.create_user("first@example.com", "First", PASSWORD, verified=True)  # owns everything from before accounts
    user = person(client, store)
    run_id = client.post("/api/research", json={"topic": "Solar panels"}).json()["run_id"]
    data = json.loads(REPORT_FILE.read_text())
    data["report_id"] = run_id
    app.state.report_registry.save(parse_report(data))
    chat = client.post("/api/sessions", json={"report_id": run_id}).json()["id"]
    wrong = client.request("DELETE", "/api/account", json={"password": "not my password"})
    assert wrong.status_code == 401 and store.user(user.id) is not None
    deleted = client.request("DELETE", "/api/account", json={"password": PASSWORD})
    assert deleted.status_code == 204
    assert store.user(user.id) is None and client.get("/api/auth/me").status_code == 401
    assert runner.deleted == [run_id] and vectors.deleted == [run_id]
    assert not app.state.report_registry.exists(run_id)
    with pytest.raises(SessionNotFoundError):
        app.state.session_store.get(chat)
    assert store.owner_of("report", run_id) is None and "account_deleted" in [e["event"] for e in store.events()]


def test_deleting_an_account_leaves_other_peoples_data_alone(
    client: TestClient, store: AccountStore, runner: FakeRunner, vectors: FakeVectorStore, on: None
) -> None:
    person(client, store, email="bilal@example.com", name="Bilal")
    bilal_run = client.post("/api/research", json={"topic": "Bilal's report"}).json()["run_id"]
    person(client, store)
    client.post("/api/research", json={"topic": "Asha's report"})
    assert client.request("DELETE", "/api/account", json={"password": PASSWORD}).status_code == 204
    assert bilal_run in runner.runs and bilal_run not in runner.deleted


def test_the_research_runner_can_delete_a_run(tmp_path: Path) -> None:
    from app.agents.research.runner import RunStore

    runs = RunStore(tmp_path / "runs.sqlite")
    runs.create("r1", "Topic", None)
    runs.append("r1", "run_started", {"topic": "Topic"})
    assert runs.delete("r1") is True and runs.get("r1") is None and list(runs.events_after("r1")) == []
    assert runs.delete("r1") is False
