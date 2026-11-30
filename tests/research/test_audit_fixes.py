"""Regression tests for the bugs found in the research-agent audit (27 Nov 2026). One test (or a few) per bug."""

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.export import validate_report_json
from app.agents.research.prompts import FAILED_TEXT, SKIPPED_TEXT
from tests.research.fakes import FakeClock
from tests.research.world import World, page_text, start_run


def action(type: str, section_id=None, **extra) -> dict:
    return {"type": type, "section_id": section_id, "title": "", "instructions": "", "position": None, "message": "",
            **extra}  # fmt: skip


class Finished:
    def __init__(self, cfg, run_id: str, clock=None):
        self.clock = clock or FakeClock()
        self.world = World()
        self.graph = self.world.graph(cfg, MemorySaver(), clock=self.clock)
        self.cfg = start_run(self.graph, cfg, run_id)
        self.before = self.graph.invoke(Command(resume={"action": "approve"}), self.cfg)
        assert self.before["status"] == "completed"

    def change(self, text: str, actions: list[dict]):
        self.world.change_actions = actions
        self.graph.invoke({"change_text": text}, self.cfg)
        return self.graph.invoke(Command(resume={"confirm": True}), self.cfg)


# ---- 1: a change request must never destroy a written section ----


def test_time_spent_reading_the_change_plan_does_not_count_against_the_change(config):
    cfg = config.with_overrides(verify_enabled=False)
    run = Finished(cfg, "audit-slow-confirm")
    run.world.change_actions = [action("shorten_section", "s2")]
    run.graph.invoke({"change_text": "Shorten section 2"}, run.cfg)
    run.clock.advance(cfg.max_run_seconds + 1)  # the person takes 10 minutes to say yes

    after = run.graph.invoke(Command(resume={"confirm": True}), run.cfg)

    s2 = after["sections"]["s2"]
    assert s2["status"] == "written" and s2["raw_text"] != SKIPPED_TEXT
    assert validate_report_json(after["report"]) == []


def test_a_change_that_fails_keeps_the_previous_text_with_a_warning(config):
    cfg = config.with_overrides(verify_enabled=False)
    run = Finished(cfg, "audit-change-fails")
    run.world.failing_writers.add("Key players")

    after = run.change("Make section 2 more detailed", [action("expand_section", "s2")])

    s2 = after["sections"]["s2"]
    assert s2["raw_text"] == run.before["sections"]["s2"]["raw_text"]
    assert s2["raw_text"] != FAILED_TEXT and s2["status"] == "written"
    assert "change_not_applied" in s2["warnings"]
    assert validate_report_json(after["report"]) == []


def test_each_change_gets_its_own_call_budget(config):
    cfg = config.with_overrides(verify_enabled=False)
    run = Finished(cfg, "audit-call-budget")
    used = int(run.before["metrics"]["llm_calls"])
    # a limit the first run already used up: before the fix every later change was skipped at once
    tight = cfg.with_overrides(max_llm_calls=max(used, 8))
    run.graph = run.world.graph(tight, run.graph.checkpointer, clock=run.clock)

    after = run.change("Shorten section 1", [action("shorten_section", "s1")])

    assert after["sections"]["s1"]["raw_text"] != SKIPPED_TEXT
    assert "change_not_applied" not in after["sections"]["s1"]["warnings"]


# ---- 2: web footnote markers ("[12]") must not become citations ----


def test_footnotes_from_web_text_are_removed_from_sentences_and_passages(make_deps_for):
    from app.agents.research.nodes.writer import format_passages, write_section
    from app.agents.research.schemas import OutlineItem, Passage, SectionState
    from tests.research.fakes import FakeLLM
    from tests.research.replies import sentence, written

    passage = Passage(passage_id="P1", source_id="S1", section_id="s1",
                      text="Sales were 5 units in 2024.[12] Exports doubled.[citation needed]")  # fmt: skip
    section = SectionState(section_id="s1", passages=[passage])
    item = OutlineItem(section_id="s1", title="Sales", goal="How big are sales?", subtopics=["x"])
    llm = FakeLLM(replies=[written([sentence("Sales were 5 units in 2024 [12].", "S1"),
                                    sentence("Exports doubled [citation needed].", "S1")])])  # fmt: skip

    result, _ = write_section({"run_id": "footnotes"}, section, item, make_deps_for(llm))

    assert "[12]" not in format_passages(section) and "[citation needed]" not in format_passages(section)
    assert result.raw_text == "Sales were 5 units in 2024 [S1]. Exports doubled [S1]."


def test_a_footnote_number_cannot_support_an_invented_number(make_deps_for):
    from app.agents.research.nodes.writer import write_section
    from app.agents.research.schemas import OutlineItem, Passage, SectionState
    from tests.research.fakes import FakeLLM
    from tests.research.replies import sentence, written

    passage = Passage(passage_id="P1", source_id="S1", section_id="s1", text="Sales grew strongly.[12]")
    section = SectionState(section_id="s1", passages=[passage])
    item = OutlineItem(section_id="s1", title="Sales", goal="g", subtopics=["x"])
    llm = FakeLLM(replies=[written([sentence("Sales grew by 12 percent.", "S1")])] * 2)

    result, stats = write_section({"run_id": "footnote-number"}, section, item, make_deps_for(llm))

    assert "12 percent" not in result.raw_text and stats.dropped.get("number_mismatch")


def test_compile_never_ships_a_leftover_footnote_marker():
    from app.agents.research.nodes.compile import renumber

    text, _ = renumber("Sales were 5 units [12] [S1].", {"S1"}, {})
    assert text == "Sales were 5 units [1]."


# ---- 11: a shortened quote keeps its own citation ----


def test_a_sentence_after_a_shortened_quote_is_split_off():
    from app.agents.research.nodes.compile import renumber
    from app.agents.research.text import sentences

    raw = "A long quote that was cut... [S1] Prices fell 10% [S2]."
    assert sentences(raw) == ["A long quote that was cut... [S1]", "Prices fell 10% [S2]."]
    text, _ = renumber(raw, {"S1", "S2"}, {})
    assert text == "A long quote that was cut... [1] Prices fell 10% [2]."


# ---- 3 and 14: a failure in the verifier's fix round must not fail the run ----


def test_a_model_failure_in_the_fix_round_keeps_the_checked_section_and_completes(config):
    world = World()
    world.verdicts = {"market size figure in report 1": "no", "market size figure in report 2": "no",
                      "market size figure in report 3": "no"}  # every first-pass claim of s1 fails: a fix round runs
    new_urls = world.urls("Market size", 3, start=4)  # pages only the fix round's queries (3 and 4) find
    for query in ("Market size query 3", "Market size query 4"):
        world.search.add(query, *new_urls)
    for n, url in enumerate(new_urls, start=4):
        world.fetcher.add(url, page_text("Market size", n))
    original = world.llm.responder
    writes = {"Market size": 0}

    def respond(messages):
        text = "\n".join(m.text for m in messages)
        if "You write ONE section" in text and "Section: Market size." in text:
            writes["Market size"] += 1
            if writes["Market size"] > 1:
                raise RuntimeError("provider outage during the fix round")
        return original(messages)

    world.llm.responder = respond
    graph = world.graph(config, MemorySaver())
    cfg = start_run(graph, config, "audit-fix-round-outage")

    result = graph.invoke(Command(resume={"action": "approve"}), cfg)

    assert result["status"] == "completed_with_warnings"
    s1 = result["sections"]["s1"]
    assert "verification_incomplete" in s1["warnings"] and s1["fix_rounds"] == 1
    assert result["sections"]["s2"]["status"] == "written"
    assert validate_report_json(result["report"]) == []


# ---- 4: a plan that removes a section and then acts on it ----


def test_remove_then_reorder_or_expand_the_same_section_asks_instead_of_crashing(config):
    cfg = config.with_overrides(verify_enabled=False)
    run = Finished(cfg, "audit-remove-then-act")

    for second in ("reorder_sections", "expand_section"):
        run.world.change_actions = [action("remove_section", "s2"), action(second, "s2", position=1)]
        result = run.graph.invoke({"change_text": "Remove section 2 and move it first"}, run.cfg)
        assert result["status"] != "failed"
        if result.get("pending_plan", {}).get("type") == "change_plan":  # the valid part is offered for confirmation
            result = run.graph.invoke(Command(resume={"confirm": False}), run.cfg)
        assert result["status"] in ("completed", "completed_with_warnings")

    # the run still accepts changes afterwards
    after = run.change("Shorten section 1", [action("shorten_section", "s1")])
    assert after["status"] in ("completed", "completed_with_warnings") and after["version"] == 2


def test_validate_plan_turns_actions_on_a_removed_section_into_questions(make_deps_for):
    from app.agents.research.nodes.change import validate_plan
    from app.agents.research.schemas import ChangeAction
    from tests.research.fakes import FakeLLM

    state = {"outline": [{"section_id": f"s{n}", "title": f"T{n}"} for n in (1, 2, 3)], "sections": {}}
    actions = [ChangeAction(type="remove_section", section_id="s2"),
               ChangeAction(type="expand_section", section_id="2")]  # fmt: skip

    plan = validate_plan("x", actions, state, make_deps_for(FakeLLM(replies=[])))

    assert [a.type for a in plan.actions] == ["remove_section", "clarify"]
    assert plan.affected_section_ids == []


# ---- 10: outline fields that go into every prompt are size-limited ----


def test_an_outline_with_a_huge_goal_or_subtopic_is_rejected(config):
    from app.agents.research.schemas import validate_outline

    good = [{"section_id": f"s{n}", "title": f"T{n}", "goal": "What?", "subtopics": ["a"]} for n in (1, 2, 3)]
    assert validate_outline(good, config) == []
    huge_goal = [dict(good[0], goal="x " * 5000), *good[1:]]
    assert any("goal is longer" in p for p in validate_outline(huge_goal, config))
    huge_subtopic = [dict(good[0], subtopics=["y" * 500]), *good[1:]]
    assert any("subtopic longer" in p for p in validate_outline(huge_subtopic, config))


# ---- 5, 12, 13 ----


def test_the_writer_retry_keeps_the_answer_with_more_cited_claims(make_deps_for):
    from app.agents.research.nodes.writer import write_section
    from app.agents.research.schemas import OutlineItem, Passage, SectionState
    from tests.research.fakes import FakeLLM
    from tests.research.replies import sentence, written

    passage = Passage(passage_id="P1", source_id="S1", section_id="s1", text="Sales were 5 units in 2024.")
    section = SectionState(section_id="s1", passages=[passage])
    item = OutlineItem(section_id="s1", title="Sales", goal="g", subtopics=["x"])
    one_claim = written([sentence("Sales were 5 units in 2024.", "S1"), sentence("Made up 99.", "S1")])
    filler = written([sentence("Sales matter.", is_claim=False), sentence("Markets change.", is_claim=False)])
    llm = FakeLLM(replies=[one_claim, filler])

    result, _ = write_section({"run_id": "best-answer"}, section, item, make_deps_for(llm))

    assert result.status != "failed" and "[S1]" in result.raw_text


def test_shorten_reads_no_new_pages(config):
    cfg = config.with_overrides(verify_enabled=False, max_domain_share_report=0.1)  # would trigger _diversify
    run = Finished(cfg, "audit-shorten-no-fetch")
    fetched = len(run.world.fetcher.fetched)

    run.change("Shorten section 1", [action("shorten_section", "s1")])

    assert len(run.world.fetcher.fetched) == fetched


# ---- 6, 7, 15: the runner ----


def _runner(cfg, world=None):
    from app.agents.research.runner import ResearchRunner

    world = world or World()
    return ResearchRunner(cfg, graph=world.graph(cfg, MemorySaver()), db_path=cfg.runs_db), world


def test_cancel_during_triage_ends_the_run_cancelled(config):
    import threading

    from app.agents.research import events

    previous = events.get_sink()
    try:
        runner, world = _runner(config.with_overrides(verify_enabled=False))
        world.triage_gate = threading.Event()
        run_id = runner.start("Electric scooters in Testland")["run_id"]
        runner.cancel(run_id)  # while triage is still working
        world.triage_gate.set()
        assert runner.wait(run_id)["status"] == "cancelled"
    finally:
        events.set_sink(previous)


def test_cancel_while_a_change_waits_for_confirmation_only_drops_the_change(config):
    from app.agents.research import events

    previous = events.get_sink()
    try:
        runner, world = _runner(config.with_overrides(verify_enabled=False))
        run_id = runner.wait(runner.start("Electric scooters in Testland")["run_id"])["run_id"]
        runner.submit_outline(run_id, {"action": "approve"})
        assert runner.wait(run_id)["status"] == "completed"
        world.change_actions = [action("shorten_section", "s1")]
        runner.submit_change(run_id, "Shorten section 1")
        assert runner.wait(run_id)["status"] == "awaiting_change_confirmation"

        runner.cancel(run_id)

        status = runner.wait(run_id)
        assert status["status"] == "completed" and status["report_version"] == 1
        runner.submit_change(run_id, "Shorten section 1")  # the report still takes changes
        assert runner.wait(run_id)["status"] == "awaiting_change_confirmation"
    finally:
        events.set_sink(previous)


def test_retry_after_the_model_was_down_while_writing_completes_the_report(config):
    from app.agents.research import events

    previous = events.get_sink()
    try:
        world = World()
        runner, _ = _runner(config.with_overrides(verify_enabled=False), world)
        run_id = runner.wait(runner.start("Electric scooters in Testland")["run_id"])["run_id"]
        respond = world.llm.responder

        def down_for_writing(messages):
            if "You write ONE section" in "\n".join(m.text for m in messages):
                raise ConnectionError("provider down")
            return respond(messages)

        world.llm.responder = down_for_writing
        runner.submit_outline(run_id, {"action": "approve"})
        failed = runner.wait(run_id)
        assert failed["status"] == "failed" and failed["error"]["code"] == "E_LLM_UNAVAILABLE"

        world.llm.responder = respond  # the provider is back
        runner.resume(run_id)
        status = runner.wait(run_id)

        assert status["status"] == "completed", status
        report = runner.report(run_id)
        assert all(s["status"] == "written" for s in report["sections"]) and validate_report_json(report) == []
    finally:
        events.set_sink(previous)


# ---- 9: warnings of one pass do not stick to later versions ----


def test_the_warnings_reducer_can_remove_items():
    from app.agents.research.state import add_unique

    assert add_unique(["budget_exceeded", "planner_fallback"], ["-budget_*", "x"]) == ["planner_fallback", "x"]
    assert add_unique(["kb_delivery_failed", "a"], ["-kb_delivery_failed"]) == ["a"]


def test_a_budget_warning_from_the_first_pass_is_gone_after_a_clean_change(config):
    cfg = config.with_overrides(verify_enabled=False)
    run = Finished(cfg, "audit-sticky-warnings")
    # pretend the first pass ran out of budget
    run.graph.update_state(run.cfg, {"warnings": ["budget_exceeded"]}, as_node="finalize")

    after = run.change("Shorten section 1", [action("shorten_section", "s1")])

    assert "budget_exceeded" not in after["warnings"]
    assert after["status"] == "completed" and after["report"]["status"] == "completed"
