import json

import httpx
import pytest

from app.agents.research.budgets import RunBudget
from app.agents.research.errors import BudgetExceeded, SearchUnavailable
from app.agents.research.schemas import SearchHit
from app.config import Settings
from app.tools import search as search_module
from app.tools.cache import DiskCache
from app.tools.search import (
    DdgsSearch,
    FallbackSearch,
    TavilySearch,
    canonical_url,
    default_search_provider,
    domain_of,
    filter_hits,
    search_many,
)
from tests.research.fakes import FakeSearch


@pytest.fixture(autouse=True)
def no_ddgs_gap(monkeypatch):
    monkeypatch.setattr(search_module, "DDGS_GAP_SECONDS", 0)


def hit(url: str, rank: int = 1, title: str = "", snippet: str = "") -> SearchHit:
    return SearchHit(url=url, title=title, snippet=snippet, rank=rank)


# ---- canonical URLs ----


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("https://www.Example.com/a/", "https://example.com/a"),
        ("HTTP://example.com/a", "http://example.com/a"),
        ("https://example.com/a#section-2", "https://example.com/a"),
        ("https://example.com/a?utm_source=x&utm_medium=y", "https://example.com/a"),
        ("https://example.com/a?b=2&a=1", "https://example.com/a?a=1&b=2"),
        ("https://example.com/a?gclid=1&fbclid=2&mc_cid=3&ref=4&ref_src=5&igshid=6&id=7", "https://example.com/a?id=7"),
        ("https://example.com/", "https://example.com/"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("https://example.com:8443/a/", "https://example.com:8443/a"),
        ("  https://example.com/a  ", "https://example.com/a"),
    ],
)
def test_canonical_url(raw, canonical):
    assert canonical_url(raw) == canonical


def test_domain_of():
    assert domain_of("https://www.News.example.com/x") == "news.example.com"
    assert domain_of("not a url") == ""


# ---- filtering ----


def test_blocked_domains_and_file_types_are_dropped_and_pdfs_kept(config):
    hits = [
        hit("https://www.facebook.com/post/1"),
        hit("https://m.youtube.com/watch?v=1"),
        hit("https://reddit.com/login?next=/r/scooters"),
        hit("https://reddit.com/r/scooters/comments/1"),  # only the login path is blocked
        hit("https://example.com/photo.JPG"),
        hit("https://example.com/report.pdf"),
        hit("ftp://example.org/file.txt"),
        hit("https://tavily.com/company/q-commerce"),
    ]

    kept = [h.url for h in filter_hits(hits, config)]

    assert kept == ["https://reddit.com/r/scooters/comments/1", "https://example.com/report.pdf"]


def test_at_most_two_hits_per_site_best_ranked_first(config):
    hits = [hit(f"https://example.com/{n}", rank=n) for n in (3, 1, 2)] + [hit("https://other.org/x", rank=4)]

    assert [h.url for h in filter_hits(hits, config)] == [
        "https://example.com/1",
        "https://example.com/2",
        "https://other.org/x",
    ]


def test_ties_in_rank_go_to_the_hit_that_shares_more_query_words(config):
    hits = [
        hit("https://a.org/x", rank=1, title="Cooking pasta"),
        hit("https://b.org/y", rank=1, title="Electric scooter sales in Testland"),
    ]

    assert filter_hits(hits, config, query="electric scooter sales")[0].url == "https://b.org/y"


def test_duplicates_are_removed_across_queries(config):
    search = FakeSearch()
    search.add("q1", "https://www.example.com/a/", "https://b.org/1")
    search.add("q2", "https://example.com/a?utm_source=x", "https://c.org/1")

    urls = [canonical_url(h.url) for h in search_many(search, ["q1", "q2", " q1 ", ""], config)]

    assert sorted(urls) == ["https://b.org/1", "https://c.org/1", "https://example.com/a"]
    assert search.queries == ["q1", "q2"]  # blank and repeated queries are searched once


# ---- search_many: budget, cache, failures, recency ----


def test_each_search_counts_against_the_budget(config):
    small = config.with_overrides(max_total_searches=2)
    search = FakeSearch()
    counters: dict[str, float] = {}

    with pytest.raises(BudgetExceeded):
        search_many(search, ["a", "b", "c"], small, counters, budget=RunBudget("r", small))
    assert search.queries == ["a", "b"] and counters["searches"] == 2


def test_a_cache_hit_avoids_a_second_provider_call(config, tmp_path):
    cache = DiskCache(tmp_path / "search", mode="readwrite")
    search = FakeSearch()
    search.add("scooters", "https://example.com/a")
    counters: dict[str, float] = {}

    first = search_many(search, ["scooters"], config, counters, cache=cache)
    second = search_many(search, ["Scooters"], config, counters, cache=cache)

    assert first == second and search.queries == ["scooters"] and counters["searches"] == 1


def test_empty_results_are_not_cached(config, tmp_path):
    cache = DiskCache(tmp_path / "search")
    search = FakeSearch()

    search_many(search, ["nothing"], config, cache=cache)
    search_many(search, ["nothing"], config, cache=cache)

    assert search.queries == ["nothing", "nothing"]


def test_the_recency_flag_reaches_the_provider(config):
    search = FakeSearch()

    search_many(search, ["latest scooter prices"], config, recent=True)

    assert search.recent_flags == [True]


def test_a_failing_query_is_skipped_and_all_failing_raises(config):
    search = FakeSearch(fail_times=1)
    search.add("b", "https://example.com/b")

    assert [h.url for h in search_many(search, ["a", "b"], config)] == ["https://example.com/b"]
    with pytest.raises(SearchUnavailable):
        search_many(FakeSearch(fail_times=5), ["a", "b"], config)


def test_zero_results_is_not_an_error(config):
    assert search_many(FakeSearch(), ["nothing found"], config) == []


# ---- providers: retries and fallback ----


class FlakyDdgs:
    """Stands in for ddgs.DDGS: fails `failures` times, then answers."""

    def __init__(self, failures: int, answer=None, error: Exception | None = None):
        self.failures = failures
        self.answer = answer if answer is not None else [{"href": "https://example.com/a", "title": "A", "body": "b"}]
        self.error = error or TimeoutError("timed out")
        self.calls: list[dict] = []

    def text(self, query, **kwargs):
        self.calls.append({"query": query, **kwargs})
        if self.failures:
            self.failures -= 1
            raise self.error
        return self.answer


def test_a_search_that_fails_twice_succeeds_on_the_third_attempt():
    client, slept = FlakyDdgs(failures=2), []
    provider = DdgsSearch(client_factory=lambda: client, sleep=slept.append, rng=lambda: 0.5)

    hits = provider.search("scooters", 5)

    assert [h.url for h in hits] == ["https://example.com/a"]
    assert slept == [1.0, 2.0]  # 1 s then 2 s (rng 0.5 means no jitter)


def test_three_failures_raise_search_unavailable():
    provider = DdgsSearch(client_factory=lambda: FlakyDdgs(failures=3), sleep=lambda s: None)

    with pytest.raises(SearchUnavailable):
        provider.search("scooters", 5)


def test_jitter_stays_within_twenty_percent():
    slept: list[float] = []
    provider = DdgsSearch(client_factory=lambda: FlakyDdgs(failures=3), sleep=slept.append, rng=lambda: 1.0)

    with pytest.raises(SearchUnavailable):
        provider.search("q", 5)
    assert slept == [pytest.approx(1.2), pytest.approx(2.4)]


def test_ddgs_maps_results_drops_links_without_url_and_passes_recency():
    client = FlakyDdgs(0, answer=[{"href": "https://a.org/1", "title": "T", "body": "S"}, {"title": "no link"}])
    provider = DdgsSearch(client_factory=lambda: client)

    hits = provider.search("  electric   scooters ", 7, recent=True)

    assert hits == [SearchHit(url="https://a.org/1", title="T", snippet="S", rank=1)]
    assert client.calls[0] == {"query": "electric scooters", "max_results": 7, "timelimit": "y", "backend": "auto"}


def test_ddgs_no_results_exception_means_zero_results():
    provider = DdgsSearch(client_factory=lambda: FlakyDdgs(5, error=RuntimeError("No results found.")))

    assert provider.search("zzzz", 5) == []


def test_an_empty_query_is_not_searched():
    client = FlakyDdgs(0)

    assert DdgsSearch(client_factory=lambda: client).search("   ", 5) == []
    assert client.calls == []


def test_tavily_request_and_response_mapping():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = {"results": [{"url": "https://a.org/1", "title": "T", "content": "C", "raw_content": "Full text."},
                            {"title": "no url"}]}  # fmt: skip
        return httpx.Response(200, json=body)

    provider = TavilySearch("tvly-key", client=httpx.Client(transport=httpx.MockTransport(handler)))

    hits = provider.search("scooters", 4, recent=True)

    assert hits == [SearchHit(url="https://a.org/1", title="T", snippet="C", rank=1, page_text="Full text.")]
    assert seen[0].headers["Authorization"] == "Bearer tvly-key"
    assert json.loads(seen[0].content) == {
        "query": "scooters",
        "max_results": 4,
        "search_depth": "basic",
        "include_raw_content": "text",
        "time_range": "year",
    }


def test_tavily_http_errors_are_retried_then_unavailable():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429)

    provider = TavilySearch("k", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda s: None)

    with pytest.raises(SearchUnavailable):
        provider.search("q", 5)
    assert len(calls) == 3


def test_the_fallback_provider_is_used_when_the_first_is_unavailable():
    first, second = FakeSearch(fail_times=1), FakeSearch()
    second.add("q", "https://example.com/a")

    hits = FallbackSearch([first, second]).search("q", 5)

    assert [h.url for h in hits] == ["https://example.com/a"]
    with pytest.raises(SearchUnavailable):
        FallbackSearch([FakeSearch(fail_times=1), FakeSearch(fail_times=1)]).search("q", 5)


def test_default_provider_order():
    no_key = Settings(_env_file=None, search_provider="ddgs", tavily_api_key="", search_extra_sources="")
    with_key = Settings(_env_file=None, search_provider="ddgs", tavily_api_key="k", search_extra_sources="")
    tavily_first = Settings(_env_file=None, search_provider="tavily", tavily_api_key="k", search_extra_sources="")

    assert default_search_provider(no_key).name == "ddgs"
    assert default_search_provider(with_key).name == "ddgs+tavily"
    assert default_search_provider(tavily_first).name == "tavily+ddgs"
    with pytest.raises(ValueError, match="TAVILY_API_KEY"):
        default_search_provider(Settings(_env_file=None, search_provider="tavily", tavily_api_key=""))


def test_wikipedia_is_added_next_to_the_main_provider_by_default():
    settings = Settings(_env_file=None, search_provider="ddgs", tavily_api_key="")
    assert default_search_provider(settings).name == "ddgs+wikipedia"


def test_supplemented_search_adds_extra_hits_after_the_top_ones_and_survives_their_failure():
    from app.tools.search import SupplementedSearch

    class Main:
        name = "main"

        def search(self, query, max_results, recent=False):
            return [SearchHit(url=f"https://m{n}.org/", rank=n) for n in (1, 2, 3)]

    class Wiki:
        name = "wikipedia"

        def search(self, query, max_results, recent=False):
            return [SearchHit(url="https://en.wikipedia.org/wiki/X", rank=1)]

    class Broken:
        name = "broken"

        def search(self, query, max_results, recent=False):
            raise SearchUnavailable()

    hits = SupplementedSearch(Main(), [Wiki(), Broken()]).search("q", 8)
    assert [h.rank for h in hits] == [1, 2, 3, 4] and hits[-1].url.startswith("https://en.wikipedia.org/")


def test_wikipedia_search_turns_api_results_into_hits():
    from app.tools.search import WikipediaSearch

    def handler(request):
        assert request.url.params["srsearch"] == "solid state battery"
        body = {"query": {"search": [{"title": "Solid-state battery", "snippet": "A <b>battery</b> type"}]}}
        return httpx.Response(200, json=body)

    provider = WikipediaSearch(client=httpx.Client(transport=httpx.MockTransport(handler)))
    hits = provider.search("solid state battery", 2)
    assert hits == [SearchHit(url="https://en.wikipedia.org/wiki/Solid-state_battery", title="Solid-state battery",
                              snippet="A battery type", rank=1)]  # fmt: skip


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_provider_that_keeps_failing_is_skipped_for_the_rest_of_the_run():
    from app.tools.search import SKIP_SECONDS

    first, second, clock = FakeSearch(fail_times=99), FakeSearch(), _Clock()
    second.add("q", "https://example.com/a")
    search = FallbackSearch([first, second], clock=clock)
    for _ in range(5):
        assert [h.url for h in search.search("q", 5)] == ["https://example.com/a"]
    assert len(first.queries) == 2, "after two failed queries the first provider is not asked (or waited on) again"
    clock.now += SKIP_SECONDS + 1
    search.search("q", 5)
    assert len(first.queries) == 3, "after the pause it is tried again"


def test_one_failure_between_successes_does_not_skip_a_provider():
    first, second, clock = FakeSearch(), FakeSearch(), _Clock()
    first.add("q", "https://example.com/first")
    search = FallbackSearch([first, second], clock=clock)
    for _ in range(3):
        first.fail_times = 1
        search.search("q", 5)  # fails, the second answers
        assert [h.url for h in search.search("q", 5)] == ["https://example.com/first"]
    assert len(first.queries) == 6


def test_the_last_provider_is_never_skipped():
    only = FakeSearch(fail_times=3)
    only.add("q", "https://example.com/a")
    search = FallbackSearch([only], clock=_Clock())
    for _ in range(3):
        with pytest.raises(SearchUnavailable):
            search.search("q", 5)
    assert [h.url for h in search.search("q", 5)] == ["https://example.com/a"]


def test_a_frozen_cache_never_searches_live(config, tmp_path):
    # PR #30 review: a query that was not saved gives no hits in the v1/v2 evaluation, never a live search
    search = FakeSearch()
    search.add("scooters", "https://example.com/a")
    search.add("bikes", "https://example.com/b")
    search_many(search, ["scooters"], config, {}, cache=DiskCache(tmp_path / "search"))
    search.queries.clear()
    counters: dict[str, float] = {}

    frozen = DiskCache(tmp_path / "search", mode="frozen")
    hits = search_many(search, ["scooters", "bikes"], config, counters, cache=frozen)

    assert [h.url for h in hits] == ["https://example.com/a"]
    assert search.queries == [] and counters == {"frozen_misses": 1}
    assert search_many(search, ["bikes"], config, {}, cache=DiskCache(tmp_path / "search", mode="frozen")) == []
