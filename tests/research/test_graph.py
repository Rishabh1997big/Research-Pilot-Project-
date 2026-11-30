import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.budgets import request_cancel
from app.agents.research.errors import RunCancelled
from app.agents.research.export import validate_report_json
from app.agents.research.graph import config_for
from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from app.agents.research.schemas import PageResult
from tests.research.world import SECTION, World, start_run


@pytest.fixture
def run_id(request) -> str:
    return f"graph-{request.node.name}"[:60]


@pytest.fixture
def v1(config):
    return config.with_overrides(verify_enabled=False)


def approve(graph, cfg):
    return graph.invoke(Command(resume={"action": "approve"}), cfg)


def test_end_to_end_topic_outline_pause_approve_report(v1, run_id, recorded_events):
    world = World()
    graph = world.graph(v1, MemorySaver())

    cfg = start_run(graph, v1, run_id)
    assert graph.get_state(cfg).values["status"] == "awaiting_outline"
    result = approve(graph, cfg)

    report = result["report"]
    assert result["status"] == "completed" and report["status"] == "completed" and report["version"] == 1
    assert validate_report_json(report) == []
    assert [s["title"] for s in report["sections"]] == ["Market size", "Key players", "Charging network"]
    assert all("[1]" in s["text"] or "[" in s["text"] for s in report["sections"])
    assert len(report["sources"]) == 9 and report["verification"] == {"enabled": False}
    assert result["metrics"]["llm_calls"] >= 1 + 1 + 3 + 3  # triage, planner, queries, writer
    types = recorded_events.types(run_id)
    assert types[:4] == ["run_started", "triage_done", "outline_ready", "outline_approved"]
    assert types[-2:] == ["report_ready", "done"] and types.count("section_written") == 3


def test_a_section_whose_pages_all_fail_becomes_no_info(v1, run_id):
    world = World()
    world.fail_pages("Key players")
    graph = world.graph(v1, MemorySaver())

    result = approve(graph, start_run(graph, v1, run_id))

    statuses = {s["section_id"]: (s["status"], s["text"]) for s in result["report"]["sections"]}
    assert statuses["s2"] == ("no_info", NO_INFO_TEXT)
    assert statuses["s1"][0] == "written" and statuses["s3"][0] == "written"
    assert result["status"] == "completed_with_warnings"


def test_an_exception_in_one_section_fails_only_that_section(v1, run_id):
    world = World()
    fetch = world.fetcher.fetch

    def explode_in_one_section(url: str) -> PageResult:
        if "charging-network" in url:
            raise KeyError("a bug in some code")
        return fetch(url)

    world.fetcher.fetch = explode_in_one_section
    graph = world.graph(v1, MemorySaver())

    result = approve(graph, start_run(graph, v1, run_id))

    sections = {s["section_id"]: s for s in result["report"]["sections"]}
    assert sections["s3"]["status"] == "failed" and sections["s3"]["text"] == FAILED_TEXT
    assert "section_error" in sections["s3"]["warnings"]
    assert sections["s1"]["status"] == sections["s2"]["status"] == "written"
    assert validate_report_json(result["report"]) == []


def test_running_out_of_time_skips_later_sections_and_still_reports(v1, run_id, clock):
    cfg_one_at_a_time = v1.with_overrides(section_concurrency=1, max_run_seconds=600)
    world = World()
    slow_fetch = world.fetcher.fetch

    def fetch(url: str) -> PageResult:
        clock.advance(250)
        return slow_fetch(url)

    world.fetcher.fetch = fetch
    graph = world.graph(cfg_one_at_a_time, MemorySaver(), clock=clock)

    result = approve(graph, start_run(graph, cfg_one_at_a_time, run_id))

    statuses = [s["status"] for s in result["report"]["sections"]]
    assert statuses == ["written", "skipped", "skipped"]  # the first finishes with what it read
    assert result["report"]["sections"][1]["text"] == SKIPPED_TEXT
    assert result["status"] == "completed_with_warnings"
    assert "budget_exceeded" in result["warnings"]


def test_cancelling_mid_run_raises_and_the_checkpoint_keeps_finished_sections(v1, run_id):
    cfg_one_at_a_time = v1.with_overrides(section_concurrency=1)
    world = World()
    fetch = world.fetcher.fetch

    def cancel_in_second_section(url: str) -> PageResult:
        if "key-players" in url:
            request_cancel(run_id)
        return fetch(url)

    world.fetcher.fetch = cancel_in_second_section
    saver = MemorySaver()
    graph = world.graph(cfg_one_at_a_time, saver)
    cfg = start_run(graph, cfg_one_at_a_time, run_id)

    with pytest.raises(RunCancelled):
        approve(graph, cfg)

    finished = [
        task.result["sections"] for task in graph.get_state(cfg).tasks if task.name == "section_worker" and task.result
    ]
    assert [list(s) for s in finished] == [["s1"]]
    assert finished[0]["s1"]["status"] == "written"


def test_parallel_sections_never_overwrite_each_other_and_source_ids_are_unique(v1, run_id):
    world = World(titles=("Market size", "Key players", "Charging network", "Battery costs", "Outlook"))
    graph = world.graph(v1, MemorySaver())

    result = approve(graph, start_run(graph, v1, run_id))

    assert set(result["sections"]) == {"s1", "s2", "s3", "s4", "s5"}
    urls = [s["url"] for s in result["sources"].values()]
    assert len(urls) == len(set(urls)) == 15
    assert sorted(result["sources"]) == sorted(f"S{n}" for n in range(1, 16))
    assert result["sources_counter"] == 15


def test_config_for_never_contains_the_raw_topic(v1):
    cfg = config_for("abc", v1, topic="A secret topic")

    assert "secret" not in str(cfg)
    assert cfg["metadata"]["version_tag"] == "dev" and cfg["max_concurrency"] == 3 and cfg["recursion_limit"] == 100


def _writer_fails(world: World, title: str, times: int) -> list[int]:
    """Make the writer of `title` fail `times` times (no AI service answered), then work. Returns the call count."""
    calls = [0]
    respond = world.respond

    def flaky(messages):
        text = "\n".join(m.text for m in messages)
        if "You write ONE section" in text and SECTION.search(text).group(1) == title:
            calls[0] += 1
            if calls[0] <= times:
                raise TimeoutError("both AI services timed out")
        return respond(messages)

    world.llm.responder = flaky
    return calls


def test_a_section_whose_writer_fails_once_is_written_on_the_second_try(v1, run_id, clock):
    from app.agents.research.graph import WRITE_RETRY_WAIT_S

    world = World()
    calls = _writer_fails(world, "Key players", times=1)
    graph = world.graph(v1, MemorySaver(), clock=clock)

    result = approve(graph, start_run(graph, v1, run_id))

    sections = {s["section_id"]: s for s in result["report"]["sections"]}
    assert calls[0] == 2, "the writing was tried once more"
    assert all(s["status"] == "written" for s in sections.values())
    assert "llm_unavailable" not in sections["s2"]["warnings"]
    assert WRITE_RETRY_WAIT_S in clock.slept
    assert validate_report_json(result["report"]) == []


def test_a_section_whose_writer_keeps_failing_fails_as_before(v1, run_id, clock):
    world = World()
    calls = _writer_fails(world, "Key players", times=99)
    graph = world.graph(v1, MemorySaver(), clock=clock)

    result = approve(graph, start_run(graph, v1, run_id))

    sections = {s["section_id"]: s for s in result["report"]["sections"]}
    assert calls[0] == 2, "one more try only"
    assert sections["s2"]["status"] == "failed" and sections["s2"]["text"] == FAILED_TEXT
    assert "llm_unavailable" in sections["s2"]["warnings"]
    assert sections["s1"]["status"] == sections["s3"]["status"] == "written"
    assert validate_report_json(result["report"]) == []


def test_no_second_try_when_the_run_is_out_of_time(v1, run_id, clock):
    world = World()
    calls = _writer_fails(world, "Key players", times=99)
    respond = world.llm.responder

    def out_of_time_after_failing(messages):
        try:
            return respond(messages)
        except TimeoutError:
            clock.advance(v1.max_run_seconds + 1)
            raise

    world.llm.responder = out_of_time_after_failing
    graph = world.graph(v1.with_overrides(section_concurrency=1), MemorySaver(), clock=clock)

    approve(graph, start_run(graph, v1, run_id))

    assert calls[0] == 1


def test_the_section_retry_waits_the_seconds_the_provider_asked_for(v1, run_id, clock):
    world = World()
    calls = [0]
    respond = world.respond

    def busy_once(messages):
        text = "\n".join(m.text for m in messages)
        if "You write ONE section" in text and SECTION.search(text).group(1) == "Key players":
            calls[0] += 1
            if calls[0] == 1:
                raise TimeoutError("Rate limit reached. Please try again in 3.5s.")
        return respond(messages)

    world.llm.responder = busy_once
    graph = world.graph(v1, MemorySaver(), clock=clock)

    result = approve(graph, start_run(graph, v1, run_id))

    assert 3.5 in clock.slept and calls[0] == 2
    assert all(s["status"] == "written" for s in result["report"]["sections"])


def _thin_first_round(world: World, title: str) -> None:
    """`title` finds one page with its first queries and two other pages with the broader second-round queries."""
    from tests.research.world import page_text

    first, *later = world.urls(title, 3, start=20)
    for query in (f"{title} query 1", f"{title} query 2"):
        world.search.add(query, first)
    for query in (f"{title} query 3", f"{title} query 4"):
        world.search.add(query, *later)
    for n, url in enumerate([first, *later], start=20):
        world.fetcher.add(url, page_text(title, n), title=f"{title} report {n}")


def test_a_section_with_one_source_looks_again_before_writing(v1, run_id):
    world = World()
    _thin_first_round(world, "Key players")
    graph = world.graph(v1, MemorySaver())

    result = approve(graph, start_run(graph, v1, run_id))

    s2 = result["sections"]["s2"]
    assert s2["search_rounds"] == 2 and len(s2["cited_source_ids"]) >= 2
    assert "single_source" not in s2["warnings"]
    assert result["sections"]["s1"]["search_rounds"] == 1, "a section with enough sources does not search again"


def test_with_enough_sources_set_to_one_a_thin_section_is_written_at_once_as_before(v1, run_id):
    cfg = v1.with_overrides(enough_sources_per_section=1)
    world = World()
    _thin_first_round(world, "Key players")
    graph = world.graph(cfg, MemorySaver())

    result = approve(graph, start_run(graph, cfg, run_id))

    s2 = result["sections"]["s2"]
    assert s2["search_rounds"] == 1 and "single_source" in s2["warnings"]
