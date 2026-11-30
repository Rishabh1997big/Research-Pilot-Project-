"""Review fixes for D6-D9: Windows-safe saving, analyses deleted with their report or account, an AI outage never
replaces a good analysis, the report version is saved, and a readable warning when recommendations crash."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.analysis import graph
from app.agents.analysis import store as store_module
from app.agents.analysis.graph import RECOMMENDATIONS_FAILED, run_analysis
from app.agents.analysis.input import load_report
from app.agents.analysis.store import AnalysisStore, default_store, store_for
from app.agents.research import errors
from app.agents.research.prompts import NO_INFO_TEXT
from app.api import analysis as analysis_api
from app.api import auth
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.config import settings
from tests.analysis.judges import JudgeModel, full_judge

ROOT = Path(__file__).resolve().parents[2]
EV = ROOT / "eval/fixtures/reports/synthetic-ev-2w.json"


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    monkeypatch.setenv("RA_LLM_RPM", "0")


def ev(report_id: str = "synthetic-ev-2w", **changes) -> dict:
    return json.loads(EV.read_text(encoding="utf-8")) | {"report_id": report_id} | changes


class RateLimitError(Exception):
    pass


def down_model() -> JudgeModel:
    def respond(prompt):
        raise RateLimitError("429")

    return JudgeModel(respond=respond)


# --- Windows: one store per folder, busy files retried ---


def test_every_request_gets_the_same_store_and_lock(tmp_path):
    assert default_store() is default_store()
    assert analysis_api.get_store() is analysis_api.get_store() is default_store()
    assert store_for(tmp_path / "a") is store_for(tmp_path / "x" / ".." / "a")
    assert store_for(tmp_path / "a") is not store_for(tmp_path / "b")


class WindowsFileRules:
    """Windows' rule, on any OS: a file that is being read cannot be replaced, and one being replaced cannot be read
    (both raise PermissionError). Each operation holds the file for a moment so overlaps really happen."""

    def __init__(self, monkeypatch) -> None:
        self.busy: set[str] = set()
        self.lock = threading.Lock()
        real_replace, real_read = os.replace, Path.read_text

        def hold(path: str, action):
            with self.lock:
                if path in self.busy:
                    raise PermissionError(f"[WinError 5] Access is denied: {path}")
                self.busy.add(path)
            try:
                time.sleep(0.002)
                return action()
            finally:
                with self.lock:
                    self.busy.discard(path)

        monkeypatch.setattr(store_module.os, "replace", lambda src, dst: hold(str(dst), lambda: real_replace(src, dst)))
        monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: hold(str(self), lambda: real_read(self, *a, **k)))


def test_saving_while_the_panel_polls_never_fails_under_windows_rules(tmp_path, monkeypatch):
    analysis = run_analysis(load_report(ev()), llm=full_judge())
    folder = tmp_path / "analysis"
    store_for(folder).save(analysis)
    WindowsFileRules(monkeypatch)
    failures: list[BaseException] = []
    stop = threading.Event()

    def poll():  # the panel: a fresh request (and store lookup) every time
        while not stop.is_set():
            try:
                assert store_for(folder).load(analysis.report_id) is not None
            except BaseException as exc:  # noqa: BLE001 (collect every failure, show them all)
                failures.append(exc)

    pollers = [threading.Thread(target=poll) for _ in range(3)]
    for thread in pollers:
        thread.start()
    try:
        for _ in range(60):  # background runs saving
            try:
                store_for(folder).save(analysis)
            except BaseException as exc:  # noqa: BLE001
                failures.append(exc)
    finally:
        stop.set()
        for thread in pollers:
            thread.join()
    assert failures == []
    assert list(folder.glob("*.tmp")) == []


def test_a_busy_file_is_retried_then_saved(tmp_path, monkeypatch):
    analysis = run_analysis(load_report(ev()), llm=full_judge())
    store = AnalysisStore(tmp_path)
    real_replace, calls = os.replace, []

    def busy_twice(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError("[WinError 32] The file is being used by another process")
        real_replace(src, dst)

    monkeypatch.setattr(store_module.os, "replace", busy_twice)
    monkeypatch.setattr(store_module, "BUSY_WAIT_SECONDS", 0)
    store.save(analysis)
    assert len(calls) == 3 and store.load(analysis.report_id) == analysis


def test_a_file_that_stays_busy_fails_cleanly(tmp_path, monkeypatch):
    analysis = run_analysis(load_report(ev()), llm=full_judge())

    def always_busy(src, dst):
        raise PermissionError("[WinError 32] busy")

    monkeypatch.setattr(store_module.os, "replace", always_busy)
    monkeypatch.setattr(store_module, "BUSY_WAIT_SECONDS", 0)
    with pytest.raises(PermissionError):
        AnalysisStore(tmp_path).save(analysis)
    assert list(tmp_path.glob("*")) == []  # no half-written or temporary file left


# --- the API, as the app runs it (the shared default store) ---


class FakeRunner:
    def __init__(self) -> None:
        self.reports: dict[str, dict] = {}
        self.deleted: list[str] = []

    def report(self, run_id: str) -> dict | None:
        if run_id not in self.reports:
            raise errors.ResearchError(errors.E_RUN_NOT_FOUND)
        return self.reports[run_id]

    def delete(self, run_id: str) -> bool:
        self.deleted.append(run_id)
        return self.reports.pop(run_id, None) is not None


@pytest.fixture
def client(tmp_path, monkeypatch):
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    jobs = analysis_api.AnalysisJobs()
    runner = FakeRunner()
    model = {"llm": full_judge()}
    app.dependency_overrides[analysis_api.get_jobs] = lambda: jobs
    app.dependency_overrides[analysis_api.get_analysis_llm] = lambda: model["llm"]
    app.dependency_overrides[auth.get_accounts] = lambda: accounts
    app.dependency_overrides[get_runner] = lambda: runner
    monkeypatch.setattr(app.state, "components", SimpleNamespace(store=None), raising=False)  # no vector store
    with TestClient(app, raise_server_exceptions=False) as test_client:
        test_client.registry, test_client.jobs, test_client.accounts = app.state.report_registry, jobs, accounts
        test_client.runner, test_client.model, test_client.store = runner, model, default_store()
        yield test_client
    for dependency in (analysis_api.get_jobs, analysis_api.get_analysis_llm, auth.get_accounts, get_runner):
        app.dependency_overrides.pop(dependency, None)


def analyse(client, payload: dict):
    client.registry.save(load_report(payload))
    assert client.post(f"/api/analysis/{payload['report_id']}").status_code == 202
    client.jobs.wait(payload["report_id"])
    return client.get(f"/api/analysis/{payload['report_id']}").json()


# --- deleting a report or an account deletes its analysis ---


def test_deleting_a_report_deletes_its_analysis(client):
    payload = ev("delete-me")
    assert analyse(client, payload)["status"] == "done"
    assert client.store.load("delete-me") is not None
    assert client.delete("/api/reports/delete-me").status_code == 204
    assert client.store.load("delete-me") is None
    assert not client.store.path("delete-me").exists()


def test_deleting_an_account_deletes_the_analyses_of_its_reports(client, monkeypatch):
    monkeypatch.setattr(settings, "accounts_required", True)
    asha = client.accounts.create_user("asha", "correct horse battery")
    bilal = client.accounts.create_user("bilal", "another fine one")
    for report_id, owner in (("asha-report", asha), ("bilal-report", bilal)):
        client.runner.reports[report_id] = ev(report_id)
        client.accounts.record_owner("report", report_id, owner.id)
        client.cookies.set(auth.COOKIE, client.accounts.new_session(owner.id, 1))
        assert analyse(client, ev(report_id))["status"] == "done"
    client.cookies.set(auth.COOKIE, client.accounts.new_session(asha.id, 1))
    response = client.request("DELETE", "/api/account", json={"password": "correct horse battery"})
    assert response.status_code == 204
    assert client.store.load("asha-report") is None
    assert client.store.load("bilal-report") is not None  # someone else's analysis stays


def test_a_failing_delete_listener_never_blocks_the_delete(client):
    client.registry.save(load_report(ev("listener-report")))

    def broken(report_id):
        raise RuntimeError("listener exploded")

    client.registry.on_delete(broken)
    try:
        assert client.delete("/api/reports/listener-report").status_code == 204
        assert not client.registry.exists("listener-report")
    finally:
        client.registry._delete_listeners.remove(broken)


# --- an AI outage never replaces a good analysis ---


def test_a_run_without_any_ai_answer_keeps_the_earlier_analysis(client):
    payload = ev("outage-report")
    good = analyse(client, payload)["analysis"]
    client.model["llm"] = down_model()
    body = analyse(client, payload)
    assert body["status"] == "failed"
    assert body["message"] == analysis_api.NO_AI_MESSAGE
    assert body["analysis"] == good  # the earlier good analysis, unchanged
    assert client.store.load("outage-report").model_dump() == good


def test_a_first_run_without_any_ai_answer_saves_nothing(client):
    client.model["llm"] = down_model()
    body = analyse(client, ev("outage-first"))
    assert body["status"] == "failed" and body["analysis"] is None
    assert client.store.load("outage-first") is None


def test_a_report_with_only_empty_sections_is_still_saved_without_ai(client):
    payload = ev("all-empty")
    payload["sections"] = [{**s, "text": NO_INFO_TEXT} for s in payload["sections"]]
    client.model["llm"] = down_model()
    body = analyse(client, payload)
    assert body["status"] == "done" and body["analysis"]["overall"]["label"] == "insufficient"


def test_a_partly_answered_run_is_saved_with_its_warnings(client):
    judge = full_judge()

    def sources_down(prompt):
        if "how each source is used" in prompt:
            raise RateLimitError("429")
        return judge.respond(prompt)

    client.model["llm"] = JudgeModel(respond=sources_down)
    body = analyse(client, ev("partial-outage"))
    assert body["status"] == "done"
    assert any("Sources" in w for w in body["analysis"]["warnings"])


# --- the report version is saved ---


def test_the_research_runs_version_is_saved(client):
    client.runner.reports["versioned"] = ev("versioned", version=4)
    assert analyse(client, ev("versioned"))["analysis"]["report_version"] == 4


def test_a_report_without_a_research_run_has_no_version(client):
    assert analyse(client, ev("no-run"))["analysis"]["report_version"] is None


def test_a_broken_version_is_ignored(client):
    client.runner.reports["odd-version"] = ev("odd-version", version="seven")
    assert analyse(client, ev("odd-version"))["analysis"]["report_version"] is None


# --- a readable warning when recommendations crash ---


def test_a_crashed_recommendations_step_has_a_readable_warning(monkeypatch):
    monkeypatch.setattr(graph.recommendations_step, "recommendations", lambda *a, **k: 1 / 0)
    analysis = run_analysis(load_report(ev()), llm=full_judge())
    assert RECOMMENDATIONS_FAILED in analysis.warnings
    assert RECOMMENDATIONS_FAILED == "The recommendations step failed and was skipped; no recommendations were made."
    assert not any(w.endswith("; insufficient.") for w in analysis.warnings)
