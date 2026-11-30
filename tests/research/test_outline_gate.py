from functools import partial

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.agents.research.checkpoint import make_checkpointer, purge_stale
from app.agents.research.nodes.outline_gate import LIMIT_MESSAGE, outline_gate_node
from app.agents.research.nodes.planner import planner_node
from app.agents.research.nodes.triage import triage_node
from app.agents.research.state import ResearchState, new_state
from tests.research import replies
from tests.research.fakes import FakeLLM

TOPIC = "Electric scooters in Testland"


def build(deps, saver, reached: list):
    def stub(state):
        reached.append([item["section_id"] for item in state["outline"]])
        return {"status": "completed"}

    builder = StateGraph(ResearchState)
    builder.add_node("triage", partial(triage_node, deps=deps))
    builder.add_node("planner", partial(planner_node, deps=deps))
    builder.add_node("outline_gate", partial(outline_gate_node, deps=deps))
    builder.add_node("stub", stub)
    builder.add_edge(START, "triage")
    builder.add_conditional_edges("triage", lambda s: "planner" if s["status"] == "planning" else END)
    builder.add_edge("planner", "outline_gate")
    builder.add_conditional_edges(
        "outline_gate",
        lambda s: "stub" if s.get("outline_approved") else "planner" if s["status"] == "planning" else END,
    )
    builder.add_edge("stub", END)
    return builder.compile(checkpointer=saver)


class Run:
    def __init__(self, deps, saver=None, run_id="gate-run"):
        self.reached: list = []
        self.graph = build(deps, saver or MemorySaver(), self.reached)
        self.config = {"configurable": {"thread_id": run_id}}
        self.run_id = run_id

    def start(self):
        return self.graph.invoke(new_state(TOPIC, self.run_id), self.config)

    def resume(self, decision):
        return self.graph.invoke(Command(resume=decision), self.config)

    def paused(self) -> dict:
        snapshot = self.graph.get_state(self.config)
        return snapshot.tasks[0].interrupts[0].value

    def values(self) -> dict:
        return self.graph.get_state(self.config).values


def llm_with_plans(*plans) -> FakeLLM:
    return FakeLLM(replies=[replies.triage(), *plans])


def test_the_graph_pauses_with_the_outline(make_deps_for):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))

    run.start()

    payload = run.paused()
    assert payload["type"] == "outline_review" and payload["errors"] == [] and payload["revisions_left"] == 3
    assert [item["section_id"] for item in payload["outline"]] == ["s1", "s2", "s3"]
    assert run.values()["status"] == "awaiting_outline" and run.reached == []


def test_approve_continues(make_deps_for, recorded_events):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()

    result = run.resume({"action": "approve"})

    assert result["outline_approved"] is True and result["sections_to_run"] == ["s1", "s2", "s3"]
    assert run.reached == [["s1", "s2", "s3"]]
    assert "outline_approved" in recorded_events.types("gate-run")


def test_an_edited_outline_keeps_known_ids_and_gives_new_sections_fresh_ones(make_deps_for):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()
    outline = run.paused()["outline"]
    edited = [
        {**outline[2], "title": "  Policy   and subsidies "},
        outline[0],
        {"title": "Battery recycling", "goal": "How are batteries recycled?", "subtopics": ["plants"]},
        {**outline[1], "section_id": "s99"},  # an unknown id counts as a new section
    ]

    result = run.resume({"action": "approve", "outline": edited})

    assert [item["section_id"] for item in result["outline"]] == ["s3", "s1", "s4", "s5"]
    assert result["outline"][0]["title"] == "Policy and subsidies"
    assert result["section_id_counter"] == 5


def test_an_invalid_edit_asks_again_with_errors(make_deps_for):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()
    outline = run.paused()["outline"]

    run.resume({"action": "approve", "outline": outline[:1]})

    payload = run.paused()
    assert any("at least 3" in e for e in payload["errors"])
    assert payload["outline"] == outline and run.reached == []
    run.resume({"action": "approve"})
    assert run.reached == [["s1", "s2", "s3"]]


def test_revise_re_plans_and_pauses_again(make_deps_for):
    llm = llm_with_plans(replies.plan(3), replies.plan(4))
    run = Run(make_deps_for(llm))
    run.start()

    run.resume({"action": "revise", "note": "Add a section on battery costs"})

    payload = run.paused()
    assert [item["section_id"] for item in payload["outline"]] == ["s4", "s5", "s6", "s7"]  # ids are never reused
    assert payload["revisions_left"] == 2
    assert "The user asked: Add a section on battery costs. Previous outline: Market size" in llm.prompt_texts()[-1]


def test_the_fourth_revision_is_refused(make_deps_for):
    run = Run(make_deps_for(llm_with_plans(*[replies.plan(3)] * 4)))
    run.start()
    for n in range(3):
        run.resume({"action": "revise", "note": f"change {n}"})

    run.resume({"action": "revise", "note": "change again"})

    assert run.paused()["errors"] == [LIMIT_MESSAGE] and run.paused()["revisions_left"] == 0


def test_cancel_ends_the_run(make_deps_for, recorded_events):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()

    result = run.resume({"action": "cancel"})

    assert result["status"] == "cancelled" and result["cancelled"] is True and run.reached == []
    assert recorded_events.types("gate-run")[-2:] == ["cancelled", "done"]


@pytest.mark.parametrize("decision", [{"action": "publish"}, {"note": "x"}, {"action": "revise"}])
def test_an_unknown_or_incomplete_decision_asks_again(make_deps_for, decision):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()

    run.resume(decision)

    assert run.paused()["errors"] and run.reached == []


def test_five_unusable_answers_fail_the_run(make_deps_for):
    run = Run(make_deps_for(llm_with_plans(replies.plan(3))))
    run.start()

    for _ in range(5):
        result = run.resume({"action": "nonsense"})

    assert result["status"] == "failed" and result["error"]["code"] == "E_OUTLINE_INVALID"


def test_a_sqlite_checkpoint_survives_a_restart(make_deps_for, tmp_path):
    path = tmp_path / "checkpoints.sqlite"
    llm = llm_with_plans(replies.plan(3))
    first = Run(make_deps_for(llm), make_checkpointer(path))
    first.start()

    # a new process: a new graph object and a new saver on the same file
    second = Run(make_deps_for(llm), make_checkpointer(path))
    assert second.paused()["type"] == "outline_review"
    second.resume({"action": "approve"})

    assert second.reached == [["s1", "s2", "s3"]]


def test_no_side_effects_before_the_interrupt(make_deps_for, recorded_events):
    llm = llm_with_plans(replies.plan(3))
    run = Run(make_deps_for(llm))
    run.start()
    calls, emitted = llm.calls, len(recorded_events.for_run("gate-run"))

    run.resume({"action": "nonsense"})  # the gate node runs again from the top
    run.resume({"action": "approve"})

    assert llm.calls == calls  # the planner was not called again
    assert recorded_events.types("gate-run")[emitted:] == ["outline_approved"]


def test_purge_stale_removes_old_waiting_runs(make_deps_for, tmp_path):
    import sqlite3

    saver = make_checkpointer(tmp_path / "cp.sqlite")
    Run(make_deps_for(llm_with_plans(replies.plan(3))), saver, run_id="old-run").start()
    runs_db = tmp_path / "runs.sqlite"
    with sqlite3.connect(runs_db) as db:
        db.execute("CREATE TABLE runs (run_id TEXT, status TEXT, updated_at TEXT)")
        db.execute("INSERT INTO runs VALUES ('old-run', 'awaiting_outline', '2020-01-01T00:00:00+00:00')")
        db.execute("INSERT INTO runs VALUES ('new-run', 'awaiting_outline', '2999-01-01T00:00:00+00:00')")

    assert purge_stale(runs_db, saver) == ["old-run"]
    assert saver.get_tuple({"configurable": {"thread_id": "old-run"}}) is None
