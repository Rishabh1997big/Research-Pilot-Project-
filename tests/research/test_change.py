import re

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.export import validate_report_json
from tests.research.world import World, page_text, start_run


@pytest.fixture
def v1(config):
    return config.with_overrides(verify_enabled=False)


def action(type: str, section_id=None, **extra) -> dict:
    return {"type": type, "section_id": section_id, "title": "", "instructions": "", "position": None, "message": "",
            **extra}  # fmt: skip


class Finished:
    """A world with a completed report, ready for change requests."""

    def __init__(self, cfg, run_id: str, titles=("Market size", "Key players", "Charging network")):
        self.world = World(titles=titles)
        self.graph = self.world.graph(cfg, MemorySaver())
        self.cfg = start_run(self.graph, cfg, run_id)
        self.before = self.graph.invoke(Command(resume={"action": "approve"}), self.cfg)
        assert self.before["status"] == "completed"
        self.fetched_before = len(self.world.fetcher.fetched)

    def more_pages(self, title: str) -> list[str]:
        """Pages that the next search round for `title` ("query 3" and "query 4") will find."""
        urls = self.world.urls(title, 3, start=4)
        for query in (f"{title} query 3", f"{title} query 4"):
            self.world.search.add(query, *urls)
        for n, url in enumerate(urls, start=4):
            self.world.fetcher.add(url, page_text(title, n))
        return urls

    def request(self, text: str, actions: list[dict]):
        self.world.change_actions = actions
        return self.graph.invoke({"change_text": text}, self.cfg)

    def confirm(self, yes: bool = True):
        return self.graph.invoke(Command(resume={"confirm": yes}), self.cfg)

    def paused(self):
        return self.graph.get_state(self.cfg).tasks[0].interrupts[0].value

    def new_fetches(self) -> list[str]:
        return self.world.fetcher.fetched[self.fetched_before :]


def raw(result, section_id):
    section = result["sections"][section_id]
    return section["raw_text"], section["content_hash"]


def test_make_section_3_more_detailed_re_runs_only_s3(v1):
    run = Finished(v1, "change-expand")
    run.more_pages("Charging network")

    run.request("Make section 3 more detailed", [action("expand_section", "s3", instructions="More detail on cost")])
    assert run.paused()["type"] == "change_plan"
    after = run.confirm()

    assert raw(after, "s1") == raw(run.before, "s1") and raw(after, "s2") == raw(run.before, "s2")
    assert raw(after, "s3") != raw(run.before, "s3")
    assert run.new_fetches() and all("charging-network" in url for url in run.new_fetches())
    assert after["sections"]["s3"]["word_target"] == 396 and after["version"] == 2
    record = after["versions"][-1]
    assert record["affected_section_ids"] == ["s3"] and record["request_text"] == "Make section 3 more detailed"
    changed = [s for s in record["section_hashes_before"] if record["section_hashes_before"][s] != record[
        "section_hashes_after"][s]]  # fmt: skip
    assert changed == ["s3"]
    assert validate_report_json(after["report"]) == []


def test_adding_a_section_creates_the_next_id_at_the_end(v1):
    run = Finished(v1, "change-add")
    run.world.add_section_pages("Government policy")

    run.request("Add a subtopic on government policy", [action("add_section", title="Government policy")])
    after = run.confirm()

    assert [i["section_id"] for i in after["outline"]] == ["s1", "s2", "s3", "s4"]
    assert after["outline"][-1]["title"] == "Government policy" and after["sections"]["s4"]["status"] == "written"
    assert all(raw(after, s) == raw(run.before, s) for s in ("s1", "s2", "s3"))
    assert after["report"]["sections"][-1]["title"] == "Government policy"


def test_replacing_sources_never_fetches_the_old_urls_again(v1):
    run = Finished(v1, "change-replace")
    old = set(run.world.urls("Key players"))
    new = run.more_pages("Key players")

    run.request("Replace the weak sources in section 2", [action("replace_sources", "s2")])
    after = run.confirm()

    assert not old & set(run.new_fetches())
    assert set(run.new_fetches()) <= set(new)
    cited_urls = {after["sources"][s]["url"] for s in after["sections"]["s2"]["cited_source_ids"]}
    assert cited_urls and not cited_urls & old


@pytest.mark.parametrize(
    ("text", "actions", "expected"),
    [
        ("make it better", [action("expand_section", "s1")], "Which section should change"),
        ("Expand section 9", [action("expand_section", "s9")], "The report has sections 1 to 3"),
        ("Expand section 9", [action("expand_section", None)], "does not exist"),
        ("remove everything", [action("remove_section", "s1")], "whole report again"),
        ("Remove section 2, then the others", [action("remove_section", "s1"), action("remove_section", "s2"),
                                               action("remove_section", "s3")], "at least one section"),
        ("Add a section on Key players", [action("add_section", title="key players")], "already a section"),
        ("What is the weather?", [action("unsupported", message="That is not about this report.")], "not about"),
    ],
)  # fmt: skip
def test_unclear_requests_change_nothing_and_do_not_pause(v1, request, text, actions, expected):
    run = Finished(v1, re.sub(r"[^A-Za-z0-9_-]+", "-", f"change-unclear-{request.node.callspec.id}")[:60])

    result = run.request(text, actions)

    if expected == "at least one section":
        assert run.paused()["plan"]["actions"][-1]["type"] == "unsupported"
        return
    assert expected in result["pending_plan"]["message"]
    assert result["pending_plan"]["type"] in ("clarify", "unsupported")
    assert not run.graph.get_state(run.cfg).tasks  # no pause
    assert all(raw(result, s) == raw(run.before, s) for s in ("s1", "s2", "s3"))
    assert result["status"] == "completed" and result["version"] == 1


def test_declining_the_plan_discards_it(v1, recorded_events):
    run = Finished(v1, "change-decline")

    run.request("Make section 1 shorter", [action("shorten_section", "s1")])
    after = run.confirm(False)

    assert after["status"] == "completed" and after["pending_plan"] is None and after["version"] == 1
    assert raw(after, "s1") == raw(run.before, "s1")
    assert "change_cancelled" in [e.data.get("code") for e in recorded_events.for_run("change-decline")]


def test_without_confirmation_changes_apply_at_once(v1):
    run = Finished(v1.with_overrides(confirm_changes=False), "change-auto")

    after = run.request("Make section 1 shorter", [action("shorten_section", "s1")])

    assert after["version"] == 2 and after["sections"]["s1"]["word_target"] == 110
    assert run.new_fetches() == []  # shorten rewrites from the existing passages, no search or fetch
    assert raw(after, "s2") == raw(run.before, "s2")


def test_reorder_and_remove_change_the_outline_without_writing(v1):
    run = Finished(v1, "change-structure")
    writes = run.world.prompts_by_kind["write"]

    run.request("Move section 3 to the top and drop section 2",
                [action("reorder_sections", "s3", position=1), action("remove_section", "s2")])  # fmt: skip
    after = run.confirm()

    assert [i["section_id"] for i in after["outline"]] == ["s3", "s1"]
    assert "s2" not in after["sections"] and run.world.prompts_by_kind["write"] == writes
    assert raw(after, "s1") == raw(run.before, "s1") and raw(after, "s3") == raw(run.before, "s3")
    first_marker = after["report"]["sections"][0]["text"].split("[", 1)[1].split("]", 1)[0]
    assert first_marker == "1"  # display numbers follow the new order
    assert after["report"]["sections"][0]["content_hash"] == run.before["sections"]["s3"]["content_hash"]


def test_two_actions_on_one_section_are_one_re_run(v1):
    run = Finished(v1, "change-merge")
    run.more_pages("Market size")
    writes = run.world.prompts_by_kind["write"]

    run.request("Expand section 1 with prices and with policy",
                [action("expand_section", "s1", instructions="prices"),
                 action("expand_section", "1", instructions="policy")])  # fmt: skip
    plan = run.paused()["plan"]
    after = run.confirm()

    assert len(plan["actions"]) == 1 and plan["actions"][0]["instructions"] == "prices policy"
    assert run.world.prompts_by_kind["write"] == writes + 1
    assert after["sections"]["s1"]["instructions"] == "prices policy"


def test_the_change_request_limit_is_enforced(v1):
    run = Finished(v1.with_overrides(max_change_requests=1, confirm_changes=False), "change-limit")
    run.request("Make section 1 shorter", [action("shorten_section", "s1")])

    result = run.request("Make section 2 shorter", [action("shorten_section", "s2")])

    assert result["error"]["code"] == "E_LIMIT_REACHED" and result["version"] == 2


def test_with_the_verifier_on_only_affected_sections_are_verified(config):
    run = Finished(config, "change-verify")
    verify_calls = run.world.prompts_by_kind["verify"]
    run.more_pages("Charging network")

    run.request("Make section 3 more detailed", [action("expand_section", "s3")])
    after = run.confirm()

    assert run.world.prompts_by_kind["verify"] == verify_calls + 1
    assert after["status"] == "completed" and validate_report_json(after["report"]) == []
