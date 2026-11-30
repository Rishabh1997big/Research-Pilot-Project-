"""D7 (A6): the analysis flow, saving, the API, owner-only access and the download (fake model, no network)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.analysis import graph
from app.agents.analysis.graph import run_analysis
from app.agents.analysis.input import load_report
from app.agents.analysis.llm import CallInfo
from app.agents.analysis.schema import Analysis
from app.agents.analysis.store import AnalysisStore, is_stale, report_hash
from app.agents.research import errors
from app.api import analysis as analysis_api
from app.api import auth
from app.api.main import app
from app.api.research import get_runner
from app.auth.store import AccountStore
from app.chatbot.kb.schema import cited_source_ids
from app.config import settings
from app.export import export_report
from tests.analysis.judges import JudgeModel, full_judge

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = [ROOT / "eval/fixtures/reports", ROOT / "eval/fixtures/real_reports", ROOT / "contracts/samples"]
REPORT_FILES = sorted(path for folder in FOLDERS for path in folder.glob("*.json"))


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    monkeypatch.setenv("RA_LLM_RPM", "0")


def data(name: str = "synthetic-ev-2w") -> dict:
    path = next(p for p in REPORT_FILES if p.stem == name)
    return json.loads(path.read_text(encoding="utf-8"))


# --- the flow ---


@pytest.mark.parametrize("path", REPORT_FILES, ids=[p.stem for p in REPORT_FILES])
def test_full_run_on_every_fixture(path):
    report = load_report(json.loads(path.read_text(encoding="utf-8")))
    info = CallInfo()
    analysis = run_analysis(report, llm=full_judge(), report_version=3, info=info)
    Analysis.model_validate(analysis.model_dump())  # round-trips
    assert analysis.report_id == report.report_id and analysis.report_version == 3
    assert analysis.report_hash == report_hash(report) and analysis.created_at and analysis.model
    assert [s.section_id for s in analysis.sections] == [
        s.section_id for s in sorted(report.sections, key=lambda s: s.index)
    ]
    assert [s.source_id for s in analysis.sources] == sorted(s.id for s in report.sources)
    assert analysis.overall.section_id == "overall"
    cited = {s.section_id: set(cited_source_ids(s.text)) for s in report.sections}
    for section in analysis.sections:
        assert set(section.evidence_source_ids) <= cited[section.section_id]
    for item in analysis.recommendations:
        assert set(item.source_ids) <= set().union(*(cited[s] for s in item.section_ids))
    assert any(r.kind == "takeaway" for r in analysis.recommendations)
    assert 0 < info.calls <= 15


def test_sections_are_judged_in_parallel_groups():
    """Long sections are judged one per call; the graph sends the calls at the same time."""
    words = " ".join(f"w{i}" for i in range(200))
    report = load_report({
        "report_id": "r1", "title": "Long", "topic": "t",
        "sections": [{"section_id": f"s{i}", "index": i, "title": f"P{i}", "text": f"{words} [1]."} for i in (1, 2, 3)],
        "sources": [{"id": 1, "url": "https://example.com/1", "title": "One"}],
    })  # fmt: skip
    barrier = threading.Barrier(3, timeout=5)
    judge = full_judge()

    def respond(prompt):
        if "ONE section" in prompt:
            barrier.wait()  # only passes when all three section calls are in flight together
        return judge.respond(prompt)

    analysis = run_analysis(report, llm=JudgeModel(respond=respond))
    assert [s.label for s in analysis.sections] == ["positive"] * 3


@pytest.mark.parametrize("step", ["judge_section_group", "source_sentiment", "overall_sentiment"])
def test_a_step_that_raises_still_gives_an_analysis_with_a_warning(monkeypatch, step):
    def boom(*args, **kwargs):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(graph.sentiment, step, boom)
    analysis = run_analysis(load_report(data()), llm=full_judge())
    assert any("step failed" in w for w in analysis.warnings)
    assert all("secret" not in w for w in analysis.warnings)
    Analysis.model_validate(analysis.model_dump())


def test_recommendations_step_that_raises(monkeypatch):
    monkeypatch.setattr(graph.recommendations_step, "recommendations", lambda *a, **k: 1 / 0)
    analysis = run_analysis(load_report(data()), llm=full_judge())
    assert analysis.recommendations == [] and any("recommendations step failed" in w for w in analysis.warnings)
    assert analysis.overall.label != "insufficient"  # the other steps still ran


def test_report_hash_is_every_section_id_and_text_in_order():
    report = load_report(data())
    changed = data()
    changed["sections"][2]["text"] += " One more sentence [2]."
    assert report_hash(report) == report_hash(data()) == report_hash(load_report(data()))
    assert report_hash(load_report(changed)) != report_hash(report)
    reordered = data()
    reordered["sections"].reverse()
    assert report_hash(reordered) == report_hash(report)  # by index, not by list position


def test_store_round_trip_and_safe_ids(tmp_path):
    store = AnalysisStore(tmp_path / "analysis")
    analysis = run_analysis(load_report(data()), llm=full_judge())
    store.save(analysis)
    assert store.load("synthetic-ev-2w") == analysis
    assert store.load("missing") is None
    for bad in ["../secrets", "a/b", "", "x" * 65, "..", "a b"]:
        assert store.load(bad) is None
        with pytest.raises(ValueError):
            store.path(bad)
    (tmp_path / "analysis" / "broken.json").write_text("{not json", encoding="utf-8")
    assert store.load("broken") is None
    assert list((tmp_path / "analysis").glob("*.tmp")) == []


# --- the API ---


@pytest.fixture
def client(tmp_path, monkeypatch):
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    store = AnalysisStore(tmp_path / "analysis")
    jobs = analysis_api.AnalysisJobs()
    model = {"llm": full_judge()}
    app.dependency_overrides[analysis_api.get_store] = lambda: store
    app.dependency_overrides[analysis_api.get_jobs] = lambda: jobs
    app.dependency_overrides[analysis_api.get_analysis_llm] = lambda: model["llm"]
    app.dependency_overrides[auth.get_accounts] = lambda: accounts
    with TestClient(app, raise_server_exceptions=False) as test_client:
        test_client.registry = app.state.report_registry
        test_client.store, test_client.jobs, test_client.accounts, test_client.model = store, jobs, accounts, model
        yield test_client
    for dependency in (analysis_api.get_store, analysis_api.get_jobs, analysis_api.get_analysis_llm, auth.get_accounts):
        app.dependency_overrides.pop(dependency, None)


def save_report(client, payload: dict) -> str:
    client.registry.save(load_report(payload))
    return payload["report_id"]


def run_and_wait(client, report_id: str):
    started = client.post(f"/api/analysis/{report_id}")
    client.jobs.wait(report_id)
    return started, client.get(f"/api/analysis/{report_id}")


def test_post_runs_in_the_background_and_get_returns_it(client):
    report_id = save_report(client, data())
    assert client.get(f"/api/analysis/{report_id}").json()["detail"]["code"] == "E_ANALYSIS_NOT_FOUND"
    started, done = run_and_wait(client, report_id)
    assert started.status_code == 202 and started.json() == {"status": "running"}
    body = done.json()
    assert done.status_code == 200 and body["status"] == "done" and body["stale"] is False
    assert Analysis.model_validate(body["analysis"]).report_id == report_id
    assert client.store.load(report_id) is not None


def test_stale_after_a_section_edit(client):
    payload = data()
    report_id = save_report(client, payload)
    run_and_wait(client, report_id)
    payload["sections"][1]["text"] = payload["sections"][1]["text"].replace("27 percent", "29 percent")
    save_report(client, payload)
    body = client.get(f"/api/analysis/{report_id}").json()
    assert body["status"] == "done" and body["stale"] is True
    assert is_stale(Analysis.model_validate(body["analysis"]), load_report(payload))


def test_unknown_report_is_404(client):
    for response in (client.post("/api/analysis/no-such-report"), client.get("/api/analysis/no-such-report")):
        assert response.status_code == 404
        assert response.json()["detail"] == {"code": "E_REPORT_NOT_FOUND", "message": "That report does not exist."}


def test_second_post_while_running_is_409(client):
    report_id = save_report(client, data())
    release = threading.Event()
    judge = full_judge()

    def slow(prompt):
        release.wait(5)
        return judge.respond(prompt)

    client.model["llm"] = JudgeModel(respond=slow)
    assert client.post(f"/api/analysis/{report_id}").status_code == 202
    second = client.post(f"/api/analysis/{report_id}")
    running = client.get(f"/api/analysis/{report_id}").json()
    release.set()
    client.jobs.wait(report_id)
    assert second.status_code == 409 and second.json()["detail"]["code"] == "E_ANALYSIS_RUNNING"
    assert running["status"] == "running" and running["analysis"] is None and running["message"]
    assert client.get(f"/api/analysis/{report_id}").json()["status"] == "done"


def test_a_crash_outside_the_steps_is_failed_with_a_plain_message(client, monkeypatch):
    report_id = save_report(client, data())

    def broken(analysis):
        raise OSError("disk full: /secret/path")

    monkeypatch.setattr(client.store, "save", broken)
    _, response = run_and_wait(client, report_id)
    body = response.json()
    assert body["status"] == "failed" and body["analysis"] is None
    assert body["message"] == "The analysis could not be completed. Please try again." and "secret" not in response.text


def test_with_accounts_on_another_person_gets_404(client, monkeypatch):
    monkeypatch.setattr(settings, "accounts_required", True)
    asha = client.accounts.create_user("asha", "correct horse battery")
    bilal = client.accounts.create_user("bilal", "another fine one")
    report_id = save_report(client, data())
    client.accounts.record_owner("report", report_id, asha.id)
    path = f"/api/analysis/{report_id}"
    client.cookies.set(auth.COOKIE, client.accounts.new_session(asha.id, 1))
    assert client.post(path).status_code == 202
    client.jobs.wait(report_id)
    assert client.get(path).status_code == 200
    client.cookies.clear()
    assert client.get(path).status_code == 401
    client.cookies.set(auth.COOKIE, client.accounts.new_session(bilal.id, 1))
    for method in (client.get, client.post):
        other, missing = method(path), method("/api/analysis/does-not-exist")
        assert other.status_code == missing.status_code == 404 and other.json() == missing.json()


# --- the download (H5) ---


class FakeRunner:
    def __init__(self, report: dict) -> None:
        self.reports = {report["report_id"]: report}

    def report(self, run_id: str) -> dict | None:
        if run_id not in self.reports:
            raise errors.ResearchError(errors.E_RUN_NOT_FOUND)
        return self.reports[run_id]


@pytest.fixture
def download(client):
    payload = data()
    runner = FakeRunner(payload)
    app.dependency_overrides[get_runner] = lambda: runner
    app.dependency_overrides[analysis_api.get_store] = lambda: client.store  # the research route uses the same store
    yield client, runner, payload
    app.dependency_overrides.pop(get_runner, None)


def fetch(client, fmt="md"):
    return client.get(f"/api/research/synthetic-ev-2w/report/download?format={fmt}")


def test_download_has_no_analysis_part_without_an_analysis(download):
    client, runner, payload = download
    for fmt in ("md", "docx", "pdf"):
        response = fetch(client, fmt)
        assert response.status_code == 200
        if fmt == "md":
            assert response.content == export_report(payload, "md")  # exactly as before
            assert b"Analysis" not in response.content


def test_download_has_the_analysis_part_when_a_fresh_analysis_exists(download):
    client, runner, payload = download
    client.store.save(run_analysis(load_report(payload), llm=full_judge()))
    text = fetch(client).content.decode()
    assert "## Analysis" in text and "Overall sentiment" in text and "Takeaways" in text
    assert text.index("## Analysis") < text.index("Sources")
    assert "Point from s1. [1][2][3] (from: Market size and growth)" in text
    for fmt in ("docx", "pdf"):
        assert fetch(client, fmt).status_code == 200


def test_download_leaves_out_a_stale_analysis(download):
    client, runner, payload = download
    client.store.save(run_analysis(load_report(payload), llm=full_judge()))
    runner.reports["synthetic-ev-2w"] = {
        **payload,
        "sections": [{**payload["sections"][0], "text": "Changed [1]."}, *payload["sections"][1:]],
    }
    response = fetch(client)
    assert b"Analysis" not in response.content
    assert response.content == export_report(runner.reports["synthetic-ev-2w"], "md")


def test_download_never_fails_because_of_the_analysis(download, monkeypatch):
    client, runner, payload = download

    def broken(report_id):
        raise RuntimeError("store exploded")

    monkeypatch.setattr(client.store, "load", broken)
    response = fetch(client)
    assert response.status_code == 200 and b"Analysis" not in response.content
