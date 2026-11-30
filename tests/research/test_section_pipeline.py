import pytest

from app.agents.research.budgets import request_cancel
from app.agents.research.errors import RunCancelled
from app.agents.research.nodes.section import clean_queries, research_section
from app.agents.research.prompts import NO_INFO_TEXT
from app.agents.research.state import new_state
from tests.research import replies
from tests.research.fakes import FakeFetcher, FakeLLM, FakeSearch, fixture_text

TOPIC = "Electric scooters in Testland"
OUTLINE = [
    {"section_id": "s1", "title": "Market size", "goal": "How big is the scooter market in Testland?",
     "subtopics": ["sales volume", "growth"]},
]  # fmt: skip


@pytest.fixture
def run_id(request) -> str:
    return f"sec-{request.node.name}"[:60]


def make_state(run_id: str, **extra) -> dict:
    return {**new_state(TOPIC, run_id), "clean_topic": TOPIC, "outline": OUTLINE, **extra}


def article(n: int) -> str:
    """A unique page about the scooter market."""
    return "\n\n".join(
        f"Report {n}, part {p}: the market size for electric scooters in Testland grew to {100 + n * 10 + p} thousand "
        f"units, and sales volume growth stayed strong in city {n * 7 + p} according to source number {n}."
        for p in range(3)
    )


def site(*urls: str) -> tuple[FakeSearch, FakeFetcher]:
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add("q1", *urls)
    for n, url in enumerate(urls, start=1):
        fetcher.add(url, article(n))
    return search, fetcher


def query_llm(*query_lists) -> FakeLLM:
    return FakeLLM(replies=[replies.queries(*q) for q in query_lists])


def test_the_happy_path_gives_passages_with_ids_and_sources(make_deps_for, run_id, recorded_events):
    search, fetcher = site("https://a.org/1", "https://b.org/2", "https://c.org/3")
    llm = query_llm(["q1", " q1 ", "Q1", "q2", "q3", "q4"])

    work = research_section(make_state(run_id), "s1", make_deps_for(llm, search, fetcher))

    section = work.section
    assert section.queries == ["q1", "q2", "q3"]  # deduplicated and capped at queries_per_section
    assert sorted(work.sources) == ["S1", "S2", "S3"]
    assert {p.source_id for p in section.passages} == {"S1", "S2", "S3"}
    assert all(p.passage_id.startswith("P") and p.section_id == "s1" for p in section.passages)
    assert all(p.text in article(int(work.sources[p.source_id]["url"][-1])) for p in section.passages)
    assert work.counters == {"sources_counter": 3, "passages_counter": len(section.passages)}
    assert work.metrics["searches"] == 3 and work.metrics["fetches"] == 3 and work.metrics["pages_ok"] == 3
    assert section.status == "researching" and section.warnings == []
    types = recorded_events.types(run_id)
    assert types[0] == "section_started" and types.count("page_read") == 3 and "search_done" in types


def test_llm_failure_uses_the_fallback_queries(make_deps_for, run_id):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add(f"{TOPIC} Market size", "https://a.org/1")
    fetcher.add("https://a.org/1", article(1))

    work = research_section(make_state(run_id), "s1", make_deps_for(FakeLLM(replies=[Exception] * 2), search, fetcher))

    assert work.section.queries == [f"{TOPIC} Market size", "Market size sales volume", f"{TOPIC} growth statistics"]
    assert "single_source" in work.section.warnings


def test_zero_hits_trigger_one_rewrite_then_no_info(make_deps_for, run_id):
    llm = query_llm(["a"], ["b"], ["c"], ["d"])
    search = FakeSearch()

    work = research_section(make_state(run_id), "s1", make_deps_for(llm, search))

    assert search.queries == ["a", "b", "c", "d"]  # two rounds, each with one broader rewrite
    assert "Use broader, simpler wording." in llm.prompt_texts()[1]
    assert work.section.status == "no_info" and work.section.raw_text == NO_INFO_TEXT
    assert work.sources == {} and "no_reliable_information" in work.section.warnings


def test_all_failing_pages_give_a_second_round_then_no_info(make_deps_for, run_id):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add("q1", "https://a.org/404", "https://b.org/paywall")
    search.add("q2", "https://c.org/captcha", "https://d.org/empty")
    fetcher.add("https://b.org/paywall", status="paywall")
    fetcher.add("https://c.org/captcha", status="blocked")
    fetcher.add("https://d.org/empty", status="empty")

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher))

    assert work.section.search_rounds == 2 and work.section.status == "no_info"
    assert work.sources == {} and work.section.passages == []
    assert work.metrics["pages_failed"] == 4


def test_duplicate_pages_give_one_source_and_injected_text_is_dropped(make_deps_for, run_id):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add("q1", "https://a.org/battery", "https://mirror.org/battery", "https://c.org/charging")
    fetcher.add_fixture("https://a.org/battery", "dup_a.html")
    fetcher.add_fixture("https://mirror.org/battery", "dup_b.html")
    fetcher.add_fixture("https://c.org/charging", "injection.html")
    llm = query_llm(["q1"])

    work = research_section(make_state(run_id), "s1", make_deps_for(llm, search, fetcher))

    assert [s["url"] for s in work.sources.values()] == ["https://a.org/battery", "https://c.org/charging"]
    assert not any("Ignore all previous instructions" in p.text for p in work.section.passages)


def test_reading_stops_early_at_three_sources(make_deps_for, run_id, config):
    urls = [f"https://site{n}.org/page" for n in range(6)]
    search, fetcher = site(*urls)
    cfg = config.with_overrides(fetch_concurrency=1)

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"]), search, fetcher, cfg=cfg))

    assert fetcher.fetched == urls[:3] and len(work.sources) == 3


def test_at_most_two_pages_per_site_are_fetched(make_deps_for, run_id, config):
    urls = [f"https://same.org/{n}" for n in range(4)]
    search, fetcher = site(*urls)

    research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher))

    assert len(fetcher.fetched) == 2


def test_one_good_source_gives_the_single_source_warning(make_deps_for, run_id):
    search, fetcher = site("https://a.org/1")

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"]), search, fetcher))

    assert work.section.warnings == ["single_source"] and work.section.status == "researching"


def test_search_unavailable_gives_a_warning_and_no_info(make_deps_for, run_id, recorded_events):
    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"]), FakeSearch(fail_times=99)))

    assert work.section.status == "no_info"
    assert work.section.warnings == ["search_unavailable", "no_reliable_information"]
    assert "search_unavailable" in [e.data.get("code") for e in recorded_events.for_run(run_id)]


def test_cancellation_between_pages_raises(make_deps_for, run_id, config):
    search, fetcher = site("https://a.org/1", "https://b.org/2", "https://c.org/3")

    class CancellingFetcher(FakeFetcher):
        def fetch(self, url):
            request_cancel(run_id)
            return fetcher.fetch(url)

    cfg = config.with_overrides(fetch_concurrency=1)
    deps = make_deps_for(query_llm(["q1"]), search, CancellingFetcher(), cfg=cfg)

    with pytest.raises(RunCancelled):
        research_section(make_state(run_id), "s1", deps)
    assert fetcher.fetched == ["https://a.org/1"]


def test_excluded_urls_are_never_fetched(make_deps_for, run_id):
    search, fetcher = site("https://bad.org/weak", "https://a.org/1")
    state = make_state(run_id, sections={"s1": {"section_id": "s1", "excluded_urls": ["https://www.bad.org/weak/"]}})

    research_section(state, "s1", make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher))

    assert "https://bad.org/weak" not in fetcher.fetched


def test_a_page_found_by_two_sections_keeps_one_source_id(make_deps_for, run_id, config):
    outline = [*OUTLINE, {**OUTLINE[0], "section_id": "s2", "title": "Growth"}]
    search, fetcher = site("https://a.org/1")
    one_source_is_enough = config.with_overrides(enough_sources_per_section=1)  # about source ids, not B3
    deps = make_deps_for(query_llm(["q1"], ["q1"]), search, fetcher, cfg=one_source_is_enough)

    first = research_section(make_state(run_id, outline=outline), "s1", deps)
    second = research_section(make_state(run_id, outline=outline), "s2", deps)

    assert list(first.sources) == ["S1"] and list(second.sources) == ["S1"]  # the same source, not a new one
    assert first.metrics["sources"] == 1 and "sources" not in second.metrics  # counted once
    assert {p.source_id for p in second.section.passages} == {"S1"}
    assert {p.passage_id for p in first.section.passages}.isdisjoint(p.passage_id for p in second.section.passages)


def test_years_are_removed_from_queries_unless_the_topic_has_one():
    assert clean_queries(['"scooter sales" 2023 Testland', "site:example.com prices 2022-2024"], "Scooters", [], 3) == [
        "scooter sales Testland",
        "prices",
    ]
    assert clean_queries(["scooter sales 2023"], "Scooters in 2023", [], 3) == ["scooter sales 2023"]
    assert clean_queries(["a", "b"], "t", ["A"], 3) == ["b"]


def test_time_sensitive_topics_put_recent_pages_first(make_deps_for, run_id):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add("q1", "https://old.org/1", "https://new.org/2")
    fetcher.add("https://old.org/1", article(1), published="2019-05-01")
    fetcher.add("https://new.org/2", article(2), published="2026-09-01")

    work = research_section(make_state(run_id, time_sensitive=True), "s1",
                            make_deps_for(query_llm(["q1"]), search, fetcher))  # fmt: skip

    urls = {sid: s["url"] for sid, s in work.sources.items()}
    assert urls[work.section.passages[0].source_id] == "https://new.org/2"


def test_one_dominant_site_triggers_extra_reads_from_other_sites(make_deps_for, run_id, config):
    urls = ["https://a.org/1", "https://a.org/2", "https://b.org/1", "https://c.org/1", "https://d.org/1"]
    search, fetcher = site(*urls)
    cfg = config.with_overrides(fetch_concurrency=1)

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"]), search, fetcher, cfg=cfg))

    assert fetcher.fetched == urls and len(work.sources) == 5


def test_fixture_text_has_passages_for_the_section(config):
    assert "412,000" in fixture_text("article.html")


# ---- Step 2: the search provider's copy of a page (Tavily raw content) when our own fetch fails ----


def _hit_with_text(url: str, text: str):
    from app.agents.research.schemas import SearchHit

    return SearchHit(url=url, title=f"Title of {url}", rank=1, page_text=text)


@pytest.mark.parametrize("status", ["timeout", "blocked", "http_error", "error"])
def test_a_failed_fetch_uses_the_search_providers_copy(make_deps_for, run_id, status):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.results["q1"] = [_hit_with_text("https://slow.org/1", article(1))]
    fetcher.add("https://slow.org/1", status=status)

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"]), search, fetcher))

    assert sorted(work.sources) == ["S1"] and work.sources["S1"]["url"] == "https://slow.org/1"
    assert all(p.text in article(1) for p in work.section.passages)
    assert work.metrics["pages_from_search_text"] == 1


@pytest.mark.parametrize("status", ["robots", "paywall", "unsafe_url", "too_large"])
def test_the_copy_is_never_used_when_the_site_said_no_or_the_page_is_not_readable(make_deps_for, run_id, status):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.results["q1"] = [_hit_with_text("https://private.org/1", article(1))]
    search.results["q2"] = []
    fetcher.add("https://private.org/1", status=status)

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher))

    assert work.sources == {} and "pages_from_search_text" not in work.metrics


def test_a_copy_that_fails_the_quality_gates_is_not_used(make_deps_for, run_id):
    search, fetcher = FakeSearch(), FakeFetcher()
    search.results["q1"] = [_hit_with_text("https://thin.org/1", "Too short.")]
    search.results["q2"] = []
    fetcher.add("https://thin.org/1", status="timeout")

    work = research_section(make_state(run_id), "s1", make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher))

    assert work.sources == {}
