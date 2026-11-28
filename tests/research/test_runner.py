import sqlite3
import threading

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research import events
from app.agents.research.checkpoint import make_checkpointer
from app.agents.research.errors import ResearchError
from app.agents.research.export import validate_report_json
from app.agents.research.runner import ResearchRunner
from tests.research.world import World

TOPIC = "Electric scooters in Testland"


@pytest.fixture(autouse=True)
def restore_sink():
    previous = events.get_sink()
    yield
    events.set_sink(previous)


@pytest.fixture
def v1(config):
    return config.with_overrides(verify_enabled=False)


def make_runner(cfg, world=None, saver=None, db=None):
    world = world or World()
    runner = ResearchRunner(cfg, graph=world.graph(cfg, saver or MemorySaver()), db_path=db or cfg.runs_db)
    return runner, world


def change(type_: str, section_id: str) -> dict:
    return {"type": type_, "section_id": section_id, "title": "", "instructions": "", "position": None, "message": ""}


def test_start_returns_at_once_and_the_run_moves_to_the_outline_review(v1):
    runner, world = make_runner(v1)
    world.triage_gate = threading.Event()

    started = runner.start(TOPIC)

    assert started["status"] in ("queued", "triaging") and len(started["run_id"]) == 12
    world.triage_gate.set()
    status = runner.wait(started["run_id"])
    assert status["status"] == "awaiting_outline"
    assert status["pending"]["type"] == "outline_review" and len(status["outline"]) == 3


def test_approve_continues_to_a_completed_report(v1):
    runner, _ = make_runner(v1)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]

    runner.submit_outline(run_id, {"action": "approve"})
    status = runner.wait(run_id)

    assert status["status"] == "completed" and status["report_version"] == 1
    assert status["progress"] == {"sections_total": 3, "sections_done": 3}
    assert validate_report_json(runner.report(run_id)) == []
    assert [r["run_id"] for r in runner.list()] == [run_id]


def test_events_are_ordered_and_replayable(v1):
    runner, _ = make_runner(v1)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]
    runner.submit_outline(run_id, {"action": "approve"})
    runner.wait(run_id)

    all_events = list(runner.events(run_id))
    later = list(runner.events(run_id, after_seq=3))

    assert [e.seq for e in all_events] == list(range(1, len(all_events) + 1))
    assert all_events[0].type == "run_started" and all_events[-1].type == "done"
    assert later == all_events[3:]


def test_the_same_idempotency_key_returns_the_same_run(v1):
    runner, _ = make_runner(v1)

    first = runner.start(TOPIC, idempotency_key="click-1")
    second = runner.start(TOPIC, idempotency_key="click-1")

    assert first["run_id"] == second["run_id"] and len(runner.list()) == 1
    runner.wait(first["run_id"])


def test_an_invalid_topic_is_refused_before_a_run_exists(v1):
    runner, _ = make_runner(v1)

    with pytest.raises(ResearchError) as caught:
        runner.start("!!")

    assert caught.value.code == "E_TOPIC_INVALID" and runner.list() == []


def test_cancel_mid_run_ends_cancelled_with_a_partial_report(v1):
    cfg = v1.with_overrides(section_concurrency=1)
    world = World()
    runner, _ = make_runner(cfg, world)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]
    fetch = world.fetcher.fetch

    def cancel_in_second_section(url):
        if "key-players" in url:
            runner.cancel(run_id)
        return fetch(url)

    world.fetcher.fetch = cancel_in_second_section
    runner.submit_outline(run_id, {"action": "approve"})
    status = runner.wait(run_id)

    assert status["status"] == "cancelled"
    report = runner.report(run_id)
    assert report is not None and validate_report_json(report) == []
    assert [s["status"] for s in report["sections"]] == ["written", "skipped", "skipped"]
    assert [e.type for e in runner.events(run_id)][-2:] == ["cancelled", "done"]


def test_cancelling_a_run_that_waits_for_the_outline_ends_it(v1):
    runner, _ = make_runner(v1)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]

    assert runner.cancel(run_id)["status"] == "cancelled"
    with pytest.raises(ResearchError) as caught:
        runner.submit_outline(run_id, {"action": "approve"})
    assert caught.value.code == "E_RUN_NOT_AWAITING"


def test_a_bug_in_the_graph_fails_the_run_with_a_ref(v1):
    runner, world = make_runner(v1)

    def broken_invoke(*args, **kwargs):
        raise ValueError("Traceback (most recent call last): secret")

    runner.graph.invoke = broken_invoke
    status = runner.wait(runner.start(TOPIC)["run_id"])

    assert status["status"] == "failed" and status["error"]["code"] == "E_INTERNAL" and status["error"]["ref"]
    assert "secret" not in str(status) and "Traceback" not in str(status)
    assert "secret" not in str([e.data for e in runner.events(status["run_id"])])


def test_a_restart_marks_working_runs_interrupted_and_resume_completes(v1, tmp_path):
    db, checkpoints = tmp_path / "runs.sqlite", tmp_path / "cp.sqlite"
    world = World()
    runner, _ = make_runner(v1, world, saver=make_checkpointer(checkpoints), db=db)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]
    # Crash simulation: research the sections, stop before compiling, and leave the run marked as working.
    runner.graph.invoke(Command(resume={"action": "approve"}), runner._cfg(run_id), interrupt_before=["compile"])
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE runs SET status = 'researching' WHERE run_id = ?", (run_id,))

    restarted, _ = make_runner(v1, world, saver=make_checkpointer(checkpoints), db=db)

    assert restarted.status(run_id)["status"] == "interrupted"
    assert "interrupted" in [e.data.get("code") for e in restarted.events(run_id, follow=False)]
    restarted.resume(run_id)
    assert restarted.wait(run_id)["status"] == "completed"


def test_wrong_state_calls_are_refused(v1):
    runner, _ = make_runner(v1)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]

    for call in (lambda: runner.submit_change(run_id, "Expand section 1"), lambda: runner.confirm_change(run_id, True),
                 lambda: runner.resume(run_id), lambda: runner.clarify(run_id, "narrower")):  # fmt: skip
        with pytest.raises(ResearchError) as caught:
            call()
        assert caught.value.code == "E_RUN_NOT_AWAITING"
    with pytest.raises(ResearchError) as caught:
        runner.status("nope")
    assert caught.value.code == "E_RUN_NOT_FOUND"


def test_a_second_concurrent_change_request_is_busy(v1):
    world = World()
    runner, _ = make_runner(v1.with_overrides(confirm_changes=False), world)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]
    runner.submit_outline(run_id, {"action": "approve"})
    runner.wait(run_id)
    world.change_actions = [change("expand_section", "s1")]
    world.fetch_gate = threading.Event()

    runner.submit_change(run_id, "Make section 1 more detailed")
    with pytest.raises(ResearchError) as caught:
        runner.submit_change(run_id, "Make section 2 more detailed")

    assert caught.value.code == "E_RUN_BUSY"
    world.fetch_gate.set()
    assert runner.wait(run_id)["status"] == "completed"
    assert runner.versions(run_id)[-1]["affected_section_ids"] == ["s1"]


def test_the_third_concurrent_run_is_queued(v1):
    world = World()
    runner, _ = make_runner(v1, world)
    world.triage_gate = threading.Event()

    ids = [runner.start(f"{TOPIC} {n}")["run_id"] for n in range(3)]

    assert runner.status(ids[2])["status"] == "queued"
    world.triage_gate.set()
    assert all(runner.wait(i)["status"] == "awaiting_outline" for i in ids)


def test_clarify_starts_a_new_run(v1):
    world = World()
    world.triage_reply = {"verdict": "too_broad", "reason": "", "suggestions": ["Scooters in Testland cities"],
                          "time_sensitive": False, "clean_topic": "x"}  # fmt: skip
    runner, _ = make_runner(v1, world)
    first = runner.wait(runner.start("Transport")["run_id"])

    assert (
        first["status"] == "needs_clarification" and first["pending"]["suggestions"][0] == "Scooters in Testland cities"
    )
    second = runner.clarify(first["run_id"], "Scooters in Testland cities")
    assert second["run_id"] != first["run_id"]
    runner.wait(second["run_id"])


def test_written_sections_are_listed_with_their_draft_while_the_report_is_written(v1):
    runner, _ = make_runner(v1)
    run_id = runner.wait(runner.start(TOPIC)["run_id"])["run_id"]
    runner.submit_outline(run_id, {"action": "approve"})
    status = runner.wait(run_id)
    assert status["sections_ready"] == []  # finished: the report itself is shown, not drafts

    ready = runner._sections_ready(run_id, "researching", runner._values(run_id))  # as seen while writing
    outline = runner._values(run_id)["outline"]
    assert [s["section_id"] for s in ready] == [i["section_id"] for i in outline]  # outline order
    assert all(s["title"] and s["preview"] and "[S" not in s["preview"] for s in ready)  # no internal markers
