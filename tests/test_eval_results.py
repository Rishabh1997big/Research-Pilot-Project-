"""E1 (B0): the evaluation results format: validation, atomic save/load and resuming."""

import os

import pytest
from pydantic import ValidationError

from eval.config import VERSIONS, version_config
from eval.results import (
    RunResult,
    TopicResult,
    done_topics,
    load_or_new,
    load_run,
    run_path,
    save_run,
    upsert_topic,
)


def make_run(**overrides) -> RunResult:
    done = TopicResult(topic_id="t01", topic="Electric two-wheelers in India", status="done", report_id="r1")
    done.set_metric("report_metrics", "sources", 12)
    done.set_metric("report_metrics", "max_domain_share", 0.25)
    done.fail_metric("report_metrics", "coverage", "judge reply invalid twice")
    done.set_metric("system_metrics", "latency_s", 81.5)
    failed = TopicResult(topic_id="t02", topic="Heat pumps", status="error", errors=[{"reason": "search failed"}])
    fields = {
        "run_name": "v1-test",
        "version_tag": "v1",
        "config": version_config("v1"),
        "models": {"judge": "fake/judge-model"},
        "prompt_versions": {"coverage": "coverage-v1"},
        "topics": [done, failed],
        "summary": {"topics_done": 1, "coverage_mean": None},
    }
    return RunResult(**{**fields, **overrides})


def test_round_trip_keeps_everything(tmp_path):
    run = make_run()
    path = save_run(run, tmp_path)

    assert path == tmp_path / "v1-test.json"
    assert load_run("v1-test", tmp_path) == run


def test_a_null_without_a_reason_is_rejected():
    with pytest.raises(ValidationError, match="report_metrics.coverage"):
        TopicResult(topic_id="t01", topic="x", status="done", report_metrics={"coverage": None})


def test_a_null_set_after_construction_is_caught_on_save(tmp_path):
    run = make_run()
    run.topics[0].chatbot_metrics["refusal_recall"] = None  # in-place change, no reason given

    with pytest.raises(ValidationError, match="chatbot_metrics.refusal_recall"):
        save_run(run, tmp_path)
    assert not run_path("v1-test", tmp_path).exists()


def test_a_reason_for_another_metric_does_not_count():
    with pytest.raises(ValidationError):
        TopicResult(
            topic_id="t01", topic="x", status="done",
            report_metrics={"coverage": None},
            errors=[{"metric": "report_metrics.sources", "reason": "something else"}],
        )  # fmt: skip


@pytest.mark.parametrize("value", ["0.5", True, [1], {"a": 1}])
def test_metric_values_must_be_numbers(value):
    with pytest.raises(ValidationError):
        TopicResult(topic_id="t01", topic="x", status="done", report_metrics={"m": value})


@pytest.mark.parametrize("status", ["error", "skipped"])
def test_an_unfinished_topic_needs_a_reason(status):
    with pytest.raises(ValidationError, match="needs a reason"):
        TopicResult(topic_id="t01", topic="x", status=status)


def test_errors_need_a_text_reason():
    with pytest.raises(ValidationError):
        TopicResult(topic_id="t01", topic="x", status="error", errors=[{"reason": ""}])


def test_unknown_metric_group_is_refused():
    with pytest.raises(ValueError, match="Unknown metric group"):
        TopicResult(topic_id="t01", topic="x", status="done").set_metric("other_metrics", "m", 1)


def test_duplicate_topic_ids_are_refused():
    topic = TopicResult(topic_id="t01", topic="x", status="done")
    with pytest.raises(ValidationError, match="Duplicate topic ids"):
        make_run(topics=[topic, topic])


@pytest.mark.parametrize("name", ["../escape", "a/b", "", "has space", ".hidden"])
def test_run_names_are_safe_file_names(name):
    with pytest.raises(ValidationError):
        make_run(run_name=name)


def test_atomic_save_leaves_no_half_file_when_replace_fails(tmp_path, monkeypatch):
    run = make_run()
    save_run(run, tmp_path)
    before = run_path("v1-test", tmp_path).read_bytes()

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken_replace)
    run.summary["topics_done"] = 2
    with pytest.raises(OSError, match="disk full"):
        save_run(run, tmp_path)

    assert run_path("v1-test", tmp_path).read_bytes() == before  # the old file is untouched
    assert [p.name for p in tmp_path.iterdir()] == ["v1-test.json"]  # and no temporary file is left behind


def test_atomic_save_leaves_no_file_when_writing_fails(tmp_path, monkeypatch):
    def broken_fsync(fd):
        raise OSError("io error")

    monkeypatch.setattr(os, "fsync", broken_fsync)
    with pytest.raises(OSError, match="io error"):
        save_run(make_run(), tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_load_or_new_creates_then_resumes(tmp_path):
    run = load_or_new("v2-test", version_tag="v2", config=version_config("v2"), results_dir=tmp_path)
    assert run.topics == [] and run.config == VERSIONS["v2"]

    upsert_topic(run, TopicResult(topic_id="t01", topic="x", status="done"))
    save_run(run, tmp_path)

    resumed = load_or_new("v2-test", version_tag="v2", results_dir=tmp_path)
    assert done_topics(resumed) == {"t01"}


def test_resuming_under_another_version_is_refused(tmp_path):
    save_run(make_run(), tmp_path)
    with pytest.raises(ValueError, match="saved as v1"):
        load_or_new("v1-test", version_tag="v2", results_dir=tmp_path)


def test_done_topics_skips_only_finished_ones():
    assert done_topics(make_run()) == {"t01"}  # t02 has status "error" and is tried again


def test_upsert_replaces_a_retried_topic():
    run = make_run()
    upsert_topic(run, TopicResult(topic_id="t02", topic="Heat pumps", status="done"))

    assert [t.topic_id for t in run.topics] == ["t01", "t02"]
    assert done_topics(run) == {"t01", "t02"}


def test_version_configs():
    assert version_config("v1") == {"verify_enabled": False, "version_tag": "v1"}
    assert version_config("v2")["verify_enabled"] is True
    frozen = version_config("v2", cache_mode="readonly", cache_dir="eval/cache/research")
    assert frozen["cache_mode"] == "readonly" and frozen["cache_dir"] == "eval/cache/research"
    version_config("v1")["verify_enabled"] = True  # a caller's change does not leak into the shared table
    assert VERSIONS["v1"]["verify_enabled"] is False
    with pytest.raises(ValueError):
        version_config("v3")
    with pytest.raises(ValueError):
        version_config("v1", cache_mode="sometimes")


# ---- review fixes (PR #23) ----


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_nan_and_infinity_are_refused_as_metric_values(bad):
    with pytest.raises(ValidationError):
        TopicResult(topic_id="t01", topic="x", status="done", chatbot_metrics={"faithfulness": bad})


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_set_metric_turns_nan_into_a_null_with_a_reason_and_the_file_loads(tmp_path, bad):
    run = make_run()
    run.topics[0].set_metric("chatbot_metrics", "faithfulness", bad)  # what RAGAS returns for an unscorable row
    save_run(run, tmp_path)

    loaded = load_run("v1-test", tmp_path)
    topic = loaded.topics[0]
    assert topic.chatbot_metrics["faithfulness"] is None
    assert any(e.metric == "chatbot_metrics.faithfulness" and "not a number" in e.reason for e in topic.errors)


def test_a_nan_written_in_place_never_reaches_the_file(tmp_path):
    run = make_run()
    save_run(run, tmp_path)
    before = run_path("v1-test", tmp_path).read_bytes()

    run.summary["coverage_mean"] = float("nan")  # bypasses set_metric
    with pytest.raises(ValidationError):
        save_run(run, tmp_path)
    assert run_path("v1-test", tmp_path).read_bytes() == before
    load_run("v1-test", tmp_path)  # still loads


def test_resuming_with_other_models_or_prompt_versions_is_refused(tmp_path):
    save_run(make_run(), tmp_path)  # saved with judge fake/judge-model and coverage-v1

    with pytest.raises(ValueError, match="other models"):
        load_or_new("v1-test", version_tag="v1", models={"judge": "fake/other-model"}, results_dir=tmp_path)
    with pytest.raises(ValueError, match="other prompt versions"):
        load_or_new("v1-test", version_tag="v1", prompt_versions={"coverage": "coverage-v2"}, results_dir=tmp_path)

    same = load_or_new("v1-test", version_tag="v1", models={"judge": "fake/judge-model"},
                       prompt_versions={"coverage": "coverage-v1"}, results_dir=tmp_path)  # fmt: skip
    assert same.models == {"judge": "fake/judge-model"}
    assert load_or_new("v1-test", version_tag="v1", results_dir=tmp_path).run_name == "v1-test"  # names not given
