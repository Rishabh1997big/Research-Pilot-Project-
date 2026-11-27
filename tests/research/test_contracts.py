import operator
from typing import Annotated, TypedDict

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.research import errors, events
from app.agents.research.config import ResearchConfig
from app.agents.research.schemas import OutlineItem, SectionState, validate_outline
from app.agents.research.state import add_numbers, add_unique, merge_sections, new_state

SPEC_DEFAULTS = {
    "min_topic_chars": 3,
    "max_topic_chars": 300,
    "min_sections": 3,
    "max_sections": 8,
    "target_sections": 5,
    "max_total_sections": 12,
    "queries_per_section": 3,
    "results_per_query": 8,
    "max_urls_per_domain_section": 2,
    "max_domain_share_report": 0.4,
    "max_pages_per_section": 6,
    "target_sources_per_section": 3,
    "min_sources_per_section": 1,
    "max_search_rounds": 2,
    "passages_per_page": 4,
    "passage_max_chars": 1200,
    "section_words": 220,
    "expand_factor": 1.8,
    "max_section_words": 600,
    "page_timeout_s": 10,
    "page_max_bytes": 2_000_000,
    "page_max_pdf_pages": 15,
    "domain_delay_s": 1.0,
    "respect_robots": True,
    "cache_mode": "readwrite",
    "cache_ttl_hours": 24,
    "section_concurrency": 3,
    "fetch_concurrency": 4,
    "max_concurrent_runs": 2,
    "max_total_searches": 40,
    "max_total_fetches": 80,
    "max_llm_calls": 150,
    "max_run_seconds": 600,
    "llm_rpm": 0,
    "verify_enabled": True,
    "verify_url_timeout_s": 8,
    "max_fix_rounds": 1,
    "confirm_changes": True,
    "max_outline_revisions": 3,
    "max_change_requests": 10,
    "kb_mode": "off",
    "version_tag": "dev",
    "languages": "en",
}


# ---- config ----


def test_config_defaults_equal_the_spec_table(config):
    assert {name: getattr(config, name) for name in SPEC_DEFAULTS} == SPEC_DEFAULTS
    assert config.cache_dir.name == "cache"


def test_config_reads_ra_environment_variables(config, monkeypatch):
    monkeypatch.setenv("RA_MAX_SECTIONS", "6")
    monkeypatch.setenv("RA_VERIFY_ENABLED", "false")

    loaded = ResearchConfig.from_env()

    assert loaded.max_sections == 6 and loaded.verify_enabled is False


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("RA_MIN_SECTIONS", "9"),  # above target_sections
        ("RA_CACHE_MODE", "sometimes"),
        ("RA_PAGE_TIMEOUT_S", "0"),
        ("RA_MAX_SECTIONS", "lots"),
    ],
)
def test_invalid_environment_values_raise_a_clear_error(config, monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match="research config"):
        ResearchConfig.from_env()


def test_with_overrides_returns_a_validated_copy(config):
    v1 = config.with_overrides(verify_enabled=False, version_tag="v1")

    assert v1.verify_enabled is False and v1.version_tag == "v1"
    assert config.verify_enabled is True  # the original is unchanged
    with pytest.raises(ValueError, match="Unknown"):
        config.with_overrides(verify_enabeld=False)
    with pytest.raises(ValueError, match="research config"):
        config.with_overrides(max_sections=2)


# ---- outline validator ----


def outline(*titles: str, ids: list[str] | None = None) -> list[OutlineItem]:
    ids = ids or [f"s{i}" for i in range(1, len(titles) + 1)]
    return [
        OutlineItem(section_id=sid, title=t, goal=f"What about {t}?", subtopics=["a", "b"])
        for sid, t in zip(ids, titles, strict=True)
    ]


def test_a_good_outline_has_no_problems(config):
    assert validate_outline(outline("Market", "Players", "Outlook"), config) == []


@pytest.mark.parametrize(
    ("items", "expected"),
    [
        (outline("Market", "market ", "Outlook"), "Two sections"),
        (outline("Market", "Outlook"), "at least 3"),
        (outline(*[f"Part {i}" for i in range(9)]), "at most 8"),
        (outline("M" * 71, "Players", "Outlook"), "longer than 70"),
        (outline("Market", "Players", "Outlook", ids=["s1", "sec-2", "s3"]), "invalid id"),
        (outline("Market", "Players", "Outlook", ids=["s1", "s1", "s3"]), "used twice"),
    ],
)
def test_the_outline_validator_catches_each_problem(config, items, expected):
    problems = validate_outline(items, config)

    assert any(expected in p for p in problems), problems


def test_the_outline_validator_checks_goals_and_subtopics(config):
    items = [o.model_dump() for o in outline("Market", "Players", "Outlook")]
    items[0]["goal"] = " "
    items[1]["subtopics"] = []

    problems = validate_outline(items, config)

    assert any("no goal" in p for p in problems) and any("subtopics" in p for p in problems)
    assert validate_outline([{"title": "x"}], config) == ["Section 1 is missing a title, goal, subtopics or id."]


# ---- reducers ----


def test_merge_sections_merges_per_section_and_removes_none():
    left = {"s1": {"v": 1}, "s2": {"v": 1}}

    assert merge_sections(left, {"s2": {"v": 2}, "s3": {"v": 1}}) == {"s1": {"v": 1}, "s2": {"v": 2}, "s3": {"v": 1}}
    assert merge_sections(left, {"s1": None}) == {"s2": {"v": 1}}
    assert left == {"s1": {"v": 1}, "s2": {"v": 1}}  # inputs are not changed


def test_add_unique_and_add_numbers():
    assert add_unique(["a", "b"], ["b", "c"]) == ["a", "b", "c"]
    assert add_numbers({"searches": 2, "llm_calls": 1}, {"searches": 3, "fetches": 1}) == {
        "searches": 5,
        "llm_calls": 1,
        "fetches": 1,
    }


class _Fan(TypedDict, total=False):
    ids: list[str]
    sections: Annotated[dict, merge_sections]
    order: Annotated[list, operator.add]


def test_parallel_section_updates_both_survive_in_a_real_graph():
    def worker(payload):
        sid = payload["sid"]
        return {"sections": {sid: SectionState(section_id=sid, status="written").model_dump()}, "order": [sid]}

    builder = StateGraph(_Fan)
    builder.add_node("worker", worker)
    builder.add_conditional_edges(START, lambda s: [Send("worker", {"sid": i}) for i in s["ids"]], ["worker"])
    builder.add_edge("worker", END)

    result = builder.compile().invoke({"ids": ["s1", "s2", "s3"], "sections": {}})

    assert set(result["sections"]) == {"s1", "s2", "s3"}
    assert all(s["status"] == "written" for s in result["sections"].values())


def test_new_state_has_every_key_the_graph_needs():
    state = new_state("Electric scooters in Testland", "a1b2c3d4e5f6")

    assert state["run_id"] == "a1b2c3d4e5f6" and state["sections"] == {} and state["metrics"] == {}


# ---- events and errors ----


def test_emit_records_numbered_events(recorded_events):
    events.emit("r1", events.RUN_STARTED, topic="x")
    events.emit("r1", events.SECTION_STARTED, section_id="s1")
    events.emit("r2", events.RUN_STARTED)

    assert [(e.seq, e.type) for e in recorded_events.for_run("r1")] == [(1, "run_started"), (2, "section_started")]
    assert recorded_events.for_run("r2")[0].seq == 1


def test_emit_never_raises_even_with_a_broken_sink():
    class Broken:
        def append(self, run_id, type, data):
            raise OSError("disk full")

    previous = events.set_sink(Broken())
    try:
        events.emit("r1", events.WARNING, code="x")
        events.emit("r1", "not_a_type")
    finally:
        events.set_sink(previous)


def test_emit_never_puts_exception_text_in_an_event(recorded_events):
    events.emit("r1", events.ERROR, code="E_INTERNAL", detail=RuntimeError("Traceback: secret key sk-123"))

    assert recorded_events.for_run("r1")[0].data["detail"] == "RuntimeError"


def test_public_error_messages_never_leak_details():
    body = errors.to_api_error(RuntimeError("Traceback (most recent call last): api_key=sk-123"), ref="abc")

    assert body == {"code": "E_INTERNAL", "message": errors.public_message("E_INTERNAL"), "ref": "abc"}
    assert all("Traceback" not in message for message in errors.PUBLIC_MESSAGES.values())
    assert errors.to_api_error(errors.SearchUnavailable())["code"] == "E_SEARCH_UNAVAILABLE"
    assert errors.public_message("E_UNKNOWN") == errors.public_message("E_INTERNAL")
    assert len(errors.new_ref()) == 8
