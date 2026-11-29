"""Step 2: each section's first search round runs while the outline is being read (app/agents/research/prefetch.py)."""

from __future__ import annotations

import pytest

from app.agents.research import prefetch
from app.agents.research.budgets import request_cancel
from app.agents.research.nodes.section import research_section
from app.agents.research.schemas import OutlineItem
from tests.research.fakes import FakeFetcher, FakeSearch
from tests.research.test_section_pipeline import OUTLINE, article, make_state, query_llm


@pytest.fixture
def run_id(request) -> str:
    rid = f"pre-{request.node.name}"[:60]
    yield rid
    prefetch.forget(rid)


@pytest.fixture
def on(config):
    return config.with_overrides(prefetch_during_outline=True)


def _world():
    search, fetcher = FakeSearch(), FakeFetcher()
    search.add("q1", "https://a.org/1", "https://b.org/2", "https://c.org/3")
    for n, url in enumerate(["https://a.org/1", "https://b.org/2", "https://c.org/3"], start=1):
        fetcher.add(url, article(n))
    return search, fetcher


def _prefetch_and_wait(state, deps, outline=OUTLINE):
    prefetch.start(state, deps, outline)
    for raw in outline:
        entry = prefetch._runs[state["run_id"]][raw["section_id"]]
        assert entry.done.wait(10)


def test_an_unchanged_section_starts_with_its_prefetched_queries_hits_and_pages(make_deps_for, run_id, on):
    search, fetcher = _world()
    llm = query_llm(["q1"])  # ONE scripted reply: a second query-generation call would find none
    deps = make_deps_for(llm, search, fetcher, cfg=on)
    state = make_state(run_id)
    _prefetch_and_wait(state, deps)
    fetched_before = list(fetcher.fetched)

    work = research_section(state, "s1", deps)

    assert sorted(work.sources) == ["S1", "S2", "S3"]
    assert work.section.queries == ["q1"] and search.queries == ["q1"]  # searched once, during the outline
    assert fetcher.fetched == fetched_before  # no page downloaded twice
    assert work.metrics["prefetched_sections"] == 1 and work.metrics["prefetched_pages"] == 3
    assert work.metrics["searches"] == 1 and work.metrics["fetches"] == 3  # still counted, once


def test_an_edited_section_is_researched_normally(make_deps_for, run_id, on):
    search, fetcher = _world()
    search.add("q2", "https://d.org/4")
    fetcher.add("https://d.org/4", article(4))
    one_source_is_enough = on.with_overrides(enough_sources_per_section=1)  # this test is about the prefetch, not B3
    deps = make_deps_for(query_llm(["q1"], ["q2"]), search, fetcher, cfg=one_source_is_enough)
    state = make_state(run_id)
    _prefetch_and_wait(state, deps)
    edited = [{**OUTLINE[0], "goal": "Who sells the most scooters in Testland?"}]

    work = research_section(make_state(run_id, outline=edited), "s1", deps)

    assert "prefetched_sections" not in work.metrics  # the prefetch was for the old goal
    assert work.section.queries == ["q2"] and search.queries == ["q1", "q2"]  # its own search round


def test_a_section_never_takes_the_same_prefetch_twice(make_deps_for, run_id, on):
    search, fetcher = _world()
    deps = make_deps_for(query_llm(["q1"]), search, fetcher, cfg=on)
    state = make_state(run_id)
    _prefetch_and_wait(state, deps)
    item = OutlineItem.model_validate(OUTLINE[0])
    assert prefetch.take(run_id, item) is not None and prefetch.take(run_id, item) is None


def test_starting_again_for_the_same_outline_does_nothing(make_deps_for, run_id, on):
    search, fetcher = _world()
    deps = make_deps_for(query_llm(["q1"]), search, fetcher, cfg=on)
    state = make_state(run_id)
    _prefetch_and_wait(state, deps)
    prefetch.start(state, deps, OUTLINE)  # the outline gate runs again when it resumes
    assert search.queries == ["q1"]


def test_off_means_no_background_work(make_deps_for, run_id, config):
    search, fetcher = _world()
    prefetch.start(make_state(run_id), make_deps_for(query_llm(["q1"]), search, fetcher, cfg=config), OUTLINE)
    assert run_id not in prefetch._runs and search.queries == []


def test_a_cancelled_run_downloads_nothing(make_deps_for, run_id, on):
    search, fetcher = _world()
    request_cancel(run_id)
    _prefetch_and_wait(make_state(run_id), make_deps_for(query_llm(["q1"]), search, fetcher, cfg=on))
    assert fetcher.fetched == []


def test_a_prefetch_still_running_is_not_waited_for_forever(make_deps_for, run_id, on, monkeypatch):
    monkeypatch.setattr(prefetch, "WAIT_SECONDS", 0.01)
    item = OutlineItem.model_validate(OUTLINE[0])
    with prefetch._lock:
        prefetch._runs[run_id] = {"s1": prefetch.Prefetched(signature=prefetch.signature(item))}  # never finishes
    assert prefetch.take(run_id, item) is None


def test_a_failing_prefetch_leaves_the_section_to_research_itself(make_deps_for, run_id, on):
    class Broken(FakeSearch):
        def search(self, query, max_results, recent=False):
            raise RuntimeError("search down")

    deps = make_deps_for(query_llm(["q1"]), Broken(), FakeFetcher(), cfg=on)
    _prefetch_and_wait(make_state(run_id), deps)
    assert prefetch.take(run_id, OutlineItem.model_validate(OUTLINE[0])) is None
