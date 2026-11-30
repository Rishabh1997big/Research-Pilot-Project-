"""E2: the freeze script, with a fake research run (no network, no keys)."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import freeze_topic_reports as freeze  # noqa: E402

from app.agents.research.evaluate import ResearchResult  # noqa: E402


def report(topic: str) -> dict:
    return {"report_id": f"r-{topic[:5]}", "topic": topic, "sections": [{"section_id": "s1", "text": "x"}]}


@pytest.fixture
def fake_run(monkeypatch):
    calls: list[tuple[str, dict]] = []
    outcomes: dict[str, str] = {}  # topic text -> "ok" | "failed" | "raise"

    def run(topic, overrides, config=None):
        calls.append((topic, overrides))
        outcome = outcomes.get(topic, "ok")
        if outcome == "raise":
            raise RuntimeError("search provider down")
        ok = outcome == "ok"
        return ResearchResult(
            run_id="run1", status="completed" if ok else "failed", report_json=report(topic) if ok else None,
            state_metrics={"llm_calls": 10}, warnings=[],
        )  # fmt: skip

    monkeypatch.setattr(freeze, "run_research_sync", run)
    monkeypatch.setattr(freeze, "model_names", lambda config: {"app_default": "fake/model"})
    return calls, outcomes


def topic_text(topic_id: str) -> str:
    return next(t.topic for t in freeze.load_topics() if t.id == topic_id)


def test_saves_reports_and_skips_saved_topics(tmp_path, fake_run):
    calls, _ = fake_run
    (tmp_path / "t01.json").write_text("{}", encoding="utf-8")  # already frozen

    freeze.freeze(["t01", "t02"], max_calls=100, rpm=0, out_dir=tmp_path, cache_dir=tmp_path / "cache")

    assert [c[0] for c in calls] == [topic_text("t02")]
    assert json.loads((tmp_path / "t02.json").read_text(encoding="utf-8"))["topic"] == topic_text("t02")
    assert (tmp_path / "t01.json").read_text(encoding="utf-8") == "{}"  # a saved report never changes
    manifest = json.loads((tmp_path / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["topics"]["t02"]["saved"] is True
    assert manifest["models"] == {"app_default": "fake/model"}


def test_uses_version_2_its_own_cache_and_never_the_knowledge_base(tmp_path, fake_run):
    calls, _ = fake_run
    freeze.freeze(["t01"], max_calls=100, rpm=7, out_dir=tmp_path, cache_dir=tmp_path / "cache")

    overrides = calls[0][1]
    assert overrides["verify_enabled"] is True and overrides["version_tag"] == "v2"
    assert overrides["cache_dir"] == tmp_path / "cache" and overrides["cache_mode"] == "readwrite"
    assert overrides["kb_mode"] == "off"
    assert overrides["llm_rpm"] == 7
    assert "data" not in Path(overrides["runs_db"]).relative_to(freeze.ROOT).parts[:1]


def test_failures_are_listed_not_hidden_and_two_in_a_row_stop(tmp_path, fake_run):
    calls, outcomes = fake_run
    outcomes[topic_text("t01")] = "failed"
    outcomes[topic_text("t02")] = "raise"

    freeze.freeze(["t01", "t02", "t03"], max_calls=100, rpm=0, out_dir=tmp_path, cache_dir=tmp_path / "cache")

    assert len(calls) == 2  # stopped before t03
    manifest = json.loads((tmp_path / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["topics"]["t01"]["status"] == "failed" and "no usable report" in manifest["topics"]["t01"]["reason"]
    assert manifest["topics"]["t02"]["status"] == "error" and "RuntimeError" in manifest["topics"]["t02"]["reason"]
    assert not (tmp_path / "t01.json").exists() and not (tmp_path / "t02.json").exists()  # tried again next time


def test_the_call_cap_stops_the_run_and_limits_each_topic(tmp_path, fake_run):
    calls, _ = fake_run
    freeze.freeze(["t01", "t02", "t03"], max_calls=15, rpm=0, out_dir=tmp_path, cache_dir=tmp_path / "cache")

    assert len(calls) == 2  # 10 calls each: the third topic is not started
    assert calls[0][1]["max_llm_calls"] == 15 and calls[1][1]["max_llm_calls"] == 5


def test_unknown_topic_ids_are_refused(tmp_path, fake_run):
    with pytest.raises(SystemExit, match="t99"):
        freeze.freeze(["t99"], max_calls=10, rpm=0, out_dir=tmp_path, cache_dir=tmp_path)
