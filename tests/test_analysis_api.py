"""D7 (A6): the analysis API and the analysis in downloads (fake runner, fake AI, temporary folders; no network)."""

from __future__ import annotations

import copy
import threading
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.jobs import AI_UNAVAILABLE, AI_UNUSABLE, AnalysisJobs
from app.agents.analysis.store import AnalysisStore
from app.agents.research import errors
from app.api import auth
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.chatbot.kb.schema import parse_report
from app.config import settings
from app.export import export_report
from tests.analysis.fakes import RuleModel, load_json
from tests.analysis.test_graph import smart_reply


class FakeRunner:
    def __init__(self) -> None:
        self.reports: dict[str, dict | None] = {}
        self.statuses: dict[str, str] = {}

    def start(self, topic: str, options: object = None, idempotency_key: str | None = None) -> dict:
        run_id = uuid.uuid4().hex[:12]
        report = copy.deepcopy(load_json("synthetic-ev-2w"))
        report.update(report_id=run_id, title=topic)
        self.reports[run_id], self.statuses[run_id] = report, "completed"
        return {"run_id": run_id, "status": "planning"}

    def status(self, run_id: str) -> dict:
        if run_id not in self.reports:
            raise errors.ResearchError(errors.E_RUN_NOT_FOUND)
        return {"run_id": run_id, "status": self.statuses[run_id]}

    def report(self, run_id: str) -> dict | None:
        self.status(run_id)
        return self.reports[run_id]

    def delete(self, run_id: str) -> bool:
        self.statuses.pop(run_id, None)
        return self.reports.pop(run_id, None) is not None


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


def use_model(rule, background: bool = False) -> AnalysisJobs:
    store = app.state.analysis_store
    jobs = AnalysisJobs(store, context=lambda: AnalysisContext(llm=RuleModel(rule=rule)), background=background)
    app.state.analysis_jobs = jobs
    return jobs


@pytest.fixture
def client(runner: FakeRunner, tmp_path: Path):
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    app.dependency_overrides[get_runner] = lambda: runner
    app.dependency_overrides[auth.get_accounts] = lambda: accounts
    saved = {name: getattr(app.state, name, None) for name in ("analysis_store", "analysis_jobs")}
    with TestClient(app, raise_server_exceptions=False) as test_client:
        app.state.analysis_store = AnalysisStore(tmp_path / "analysis")
        use_model(smart_reply)
        test_client.accounts = accounts
        yield test_client
    for name, value in saved.items():
        setattr(app.state, name, value)
    app.dependency_overrides.pop(get_runner, None)
    app.dependency_overrides.pop(auth.get_accounts, None)


def new_report(client: TestClient) -> str:
    return client.post("/api/research", json={"topic": "Electric two-wheelers"}).json()["run_id"]


def test_start_then_read_a_done_analysis(client: TestClient, runner: FakeRunner):
    run_id = new_report(client)
    started = client.post(f"/api/analysis/{run_id}")
    assert started.status_code == 202 and started.json() == {"status": "running"}
    got = client.get(f"/api/analysis/{run_id}")
    body = got.json()
    assert got.status_code == 200
    assert (body["status"], body["stale"], body["message"]) == ("done", False, None)
    assert body["analysis"]["report_id"] == run_id and body["analysis"]["overall"]["label"] == "positive"
    assert len(body["analysis"]["sections"]) == len(runner.reports[run_id]["sections"])


def test_an_edited_report_makes_the_analysis_stale(client: TestClient, runner: FakeRunner):
    run_id = new_report(client)
    client.post(f"/api/analysis/{run_id}")
    runner.reports[run_id]["sections"][0]["text"] += " A new finding [1]."
    body = client.get(f"/api/analysis/{run_id}").json()
    assert body["status"] == "done" and body["stale"] is True
    client.post(f"/api/analysis/{run_id}")  # analysing again makes it current
    assert client.get(f"/api/analysis/{run_id}").json()["stale"] is False


def test_errors_are_plain(client: TestClient, runner: FakeRunner):
    missing = client.post("/api/analysis/no-such-report")
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "E_REPORT_NOT_FOUND"
    assert client.get("/api/analysis/no-such-report").json()["detail"]["code"] == "E_REPORT_NOT_FOUND"
    assert client.post("/api/analysis/bad.id").status_code == 404
    run_id = new_report(client)
    never = client.get(f"/api/analysis/{run_id}")
    assert never.status_code == 404 and never.json()["detail"] == {
        "code": "E_ANALYSIS_NOT_FOUND", "message": "This report has not been analysed yet."
    }  # fmt: skip
    runner.statuses[run_id] = "researching"
    writing = client.post(f"/api/analysis/{run_id}")
    assert writing.status_code == 409 and writing.json()["detail"]["code"] == "E_REPORT_NOT_READY"


def test_a_second_start_while_running_is_409(client: TestClient):
    release = threading.Event()

    def slow(prompt: str) -> str:
        release.wait(timeout=5)
        return smart_reply(prompt)

    jobs = use_model(slow, background=True)
    run_id = new_report(client)
    assert client.post(f"/api/analysis/{run_id}").status_code == 202
    running = client.get(f"/api/analysis/{run_id}").json()
    assert running == {"status": "running", "analysis": None, "stale": False, "message": None}
    again = client.post(f"/api/analysis/{run_id}")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "E_ANALYSIS_RUNNING"
    release.set()
    for _ in range(250):
        if jobs.state(run_id) is None:
            break
        threading.Event().wait(0.02)
    assert client.get(f"/api/analysis/{run_id}").json()["status"] == "done"


def test_no_ai_gives_failed_with_a_plain_message(client: TestClient):
    use_model(lambda prompt: ConnectionError("secret provider detail"))
    run_id = new_report(client)
    client.post(f"/api/analysis/{run_id}")
    body = client.get(f"/api/analysis/{run_id}").json()
    assert body == {"status": "failed", "analysis": None, "stale": False, "message": AI_UNAVAILABLE}
    assert "secret" not in str(body)


def test_a_report_without_a_run_is_read_from_the_report_registry(client: TestClient):
    data = load_json("synthetic-remote-work")
    app.state.report_registry.save(parse_report(data))
    try:
        assert client.post(f"/api/analysis/{data['report_id']}").status_code == 202
        assert client.get(f"/api/analysis/{data['report_id']}").json()["analysis"]["report_id"] == data["report_id"]
    finally:
        app.state.report_registry.delete(data["report_id"])


def test_with_accounts_on_only_the_owner_can_analyse(client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "accounts_required", True)
    accounts = client.accounts
    asha, bilal = accounts.create_user("asha", "correct horse battery"), accounts.create_user("bilal", "another one")
    client.cookies.set(auth.COOKIE, accounts.new_session(asha.id, 1))
    run_id = new_report(client)
    assert client.post(f"/api/analysis/{run_id}").status_code == 202
    assert client.get(f"/api/analysis/{run_id}").status_code == 200
    client.cookies.clear()
    assert client.get(f"/api/analysis/{run_id}").status_code == 401
    assert client.post(f"/api/analysis/{run_id}").status_code == 401
    client.cookies.set(auth.COOKIE, accounts.new_session(bilal.id, 1))
    other, missing = client.get(f"/api/analysis/{run_id}"), client.get("/api/analysis/does-not-exist")
    assert other.status_code == missing.status_code == 404 and other.json() == missing.json()
    assert client.post(f"/api/analysis/{run_id}").status_code == 404


# ---- the analysis in downloads (H5) ----


def test_downloads_have_an_analysis_part_only_when_a_fresh_analysis_exists(client: TestClient, runner: FakeRunner):
    run_id = new_report(client)
    path = f"/api/research/{run_id}/report/download"
    plain = client.get(path, params={"format": "md"})
    assert plain.content == export_report(runner.reports[run_id], "md")  # no analysis: exactly as before
    assert b"## Analysis" not in plain.content

    client.post(f"/api/analysis/{run_id}")
    with_analysis = client.get(path, params={"format": "md"}).content.decode()
    assert "## Analysis" in with_analysis and "Overall sentiment" in with_analysis
    assert with_analysis.index("## Analysis") < with_analysis.index("## Sources")
    for fmt in ("pdf", "docx"):
        assert client.get(path, params={"format": fmt}).status_code == 200

    runner.reports[run_id]["sections"][0]["text"] += " A new finding [1]."  # now stale: left out
    stale = client.get(path, params={"format": "md"})
    assert b"## Analysis" not in stale.content
    assert stale.content == export_report(runner.reports[run_id], "md")


def test_an_unreadable_saved_analysis_never_breaks_a_download(client: TestClient, runner: FakeRunner):
    run_id = new_report(client)
    folder = app.state.analysis_store.directory
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{run_id}.json").write_text("{not json", encoding="utf-8")
    response = client.get(f"/api/research/{run_id}/report/download", params={"format": "md"})
    assert response.status_code == 200 and response.content == export_report(runner.reports[run_id], "md")


# ---- PR #30 review ----


def wait_until_done(jobs: AnalysisJobs, run_id: str) -> None:
    for _ in range(250):
        if jobs.state(run_id) is None or jobs.state(run_id).status != "running":
            return
        threading.Event().wait(0.02)


def test_deleting_a_report_deletes_its_analysis(client: TestClient):
    data = load_json("synthetic-remote-work")
    app.state.report_registry.save(parse_report(data))
    try:
        client.post(f"/api/analysis/{data['report_id']}")
        assert app.state.analysis_store.load(data["report_id"]) is not None
    finally:
        app.state.report_registry.delete(data["report_id"])  # the registry's delete listener
    assert app.state.analysis_store.load(data["report_id"]) is None
    assert client.get(f"/api/analysis/{data['report_id']}").status_code == 404


def test_deleting_a_run_with_its_account_deletes_its_analysis_even_outside_the_knowledge_base(
    client: TestClient, runner: FakeRunner
):
    from types import SimpleNamespace

    from app.api.account import _delete_run

    run_id = new_report(client)  # analysed from the run's report; it never reached the report registry
    client.post(f"/api/analysis/{run_id}")
    assert app.state.analysis_store.load(run_id) is not None
    assert not app.state.report_registry.exists(run_id)
    assert _delete_run(SimpleNamespace(app=app), runner, run_id) is True
    assert app.state.analysis_store.load(run_id) is None


def test_a_report_deleted_while_its_analysis_runs_gets_no_analysis_back(client: TestClient, runner: FakeRunner):
    from app.api.analysis import forget_analysis

    release = threading.Event()

    def slow(prompt: str) -> str:
        release.wait(timeout=5)
        return smart_reply(prompt)

    jobs = use_model(slow, background=True)
    run_id = new_report(client)
    assert client.post(f"/api/analysis/{run_id}").status_code == 202
    forget_analysis(app, run_id)  # the report is deleted while the analysis runs
    release.set()
    for _ in range(100):  # the background run finishes on its own; give it time to (not) save
        threading.Event().wait(0.02)
    assert app.state.analysis_store.load(run_id) is None
    assert jobs.state(run_id) is None


def test_unusable_ai_answers_never_replace_an_earlier_analysis(client: TestClient):
    run_id = new_report(client)
    client.post(f"/api/analysis/{run_id}")
    good = client.get(f"/api/analysis/{run_id}").json()["analysis"]
    assert good["overall"]["label"] == "positive"

    use_model(lambda prompt: "this is not the JSON the schema asks for")  # the AI answers, but never usably
    assert client.post(f"/api/analysis/{run_id}").status_code == 202
    body = client.get(f"/api/analysis/{run_id}").json()
    assert (body["status"], body["message"]) == ("failed", AI_UNUSABLE)
    assert body["analysis"] == good  # the earlier analysis is kept, not overwritten by an empty one


def test_unusable_ai_answers_on_a_first_analysis_save_nothing(client: TestClient):
    use_model(lambda prompt: "not JSON")
    run_id = new_report(client)
    client.post(f"/api/analysis/{run_id}")
    body = client.get(f"/api/analysis/{run_id}").json()
    assert body == {"status": "failed", "analysis": None, "stale": False, "message": AI_UNUSABLE}
    assert app.state.analysis_store.load(run_id) is None


def test_a_run_waiting_for_outline_approval_is_not_called_missing(client: TestClient, runner: FakeRunner):
    from app.api.analysis import AWAITING_OUTLINE, NO_REPORT

    run_id = new_report(client)
    runner.statuses[run_id], runner.reports[run_id] = "awaiting_outline", None
    waiting = client.post(f"/api/analysis/{run_id}")
    assert waiting.status_code == 409
    assert waiting.json()["detail"] == {"code": "E_REPORT_NOT_READY", "message": AWAITING_OUTLINE}

    runner.statuses[run_id] = "refused"  # ended without a report
    refused = client.post(f"/api/analysis/{run_id}")
    assert refused.status_code == 409 and refused.json()["detail"]["message"] == NO_REPORT
    assert client.post("/api/analysis/no-such-run").json()["detail"]["code"] == "E_REPORT_NOT_FOUND"  # unchanged


def test_an_analysis_saved_by_the_code_on_main_is_still_shown(client: TestClient, runner: FakeRunner):
    # written by main's analysis code (before this PR) for contracts/samples/edge_25_sources.json
    saved = Path(__file__).parent / "analysis" / "fixtures" / "saved_on_main_edge-25-sources.json"
    report = load_json("edge_25_sources")
    runner.reports[report["report_id"]], runner.statuses[report["report_id"]] = report, "completed"
    folder = app.state.analysis_store.directory
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "edge-25-sources.json").write_bytes(saved.read_bytes())

    body = client.get("/api/analysis/edge-25-sources").json()
    assert (body["status"], body["stale"]) == ("done", False)
    assert body["analysis"]["report_id"] == "edge-25-sources"
