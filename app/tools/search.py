"""RA3 (tracker T04): web search providers, canonical URLs, filtering and per-run search budgets.

    from app.tools.search import default_search_provider, search_many

    provider = default_search_provider()       # SEARCH_PROVIDER first, the other one as fallback when configured
    hits = search_many(provider, queries, config, counters, budget=budget, cache=cache, recent=False)

Providers follow the SearchProvider protocol (spec 3.5): search(query, max_results, recent) returns SearchHit
objects, [] for "no results", and raises SearchUnavailable only after its own retries (3 attempts, waits of 1, 2 and
4 seconds with 20% jitter). FallbackSearch tries the next provider on SearchUnavailable.

What we learnt in testing (T04): DuckDuckGo alone returned nothing (HTTP 202), other engines answered 403 or timed
out, and one ddgs query took 10 to 50 seconds; Tavily answered in about 3 seconds. So ddgs uses its "auto" backend
and sends one request at a time with a gap, also when parallel sections search at once.

search_many() runs a section's queries one after another, counts each real search against max_total_searches
(cache hits are free), keeps results in the disk cache keyed by (provider, query, recent), and merges the hits with
filter_hits(): one hit per canonical URL, http(s) only, no social media or non-text files, at most
max_urls_per_domain_section hits per site, best ranked first.
"""

from __future__ import annotations

import logging
import random
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.agents.research.budgets import RunBudget
from app.agents.research.config import ResearchConfig
from app.agents.research.errors import SearchUnavailable
from app.agents.research.schemas import SearchHit
from app.config import Settings, settings
from app.tools.cache import DiskCache
from app.tools.source_quality import RANK_SHIFT, quality_tier

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10
MAX_PAGE_TEXT_CHARS = 200_000  # a search provider's page text is kept up to this length
RETRY_WAITS = (1.0, 2.0, 4.0)
JITTER = 0.2
DDGS_GAP_SECONDS = 1.0
TAVILY_URL = "https://api.tavily.com/search"

# Not citable evidence: social media, video, and the search provider's own pages (in testing Tavily returned its
# company-database page for an unrelated firm). An entry with a "/" blocks only that path prefix.
BLOCKED_DOMAINS = (
    "facebook.com",
    "instagram.com",
    "x.com",
    "twitter.com",
    "pinterest.com",
    "tiktok.com",
    "linkedin.com",
    "youtube.com",
    "youtu.be",
    "reddit.com/login",
    "tavily.com",
)
BLOCKED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".zip", ".mp4", ".mp3", ".exe")
TRACKING_PARAMS = {"gclid", "fbclid", "ref", "ref_src", "igshid", "msclkid"}  # plus utm_* and mc_*
WORD = re.compile(r"[a-z0-9]+")


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, max_results: int, recent: bool = False) -> list[SearchHit]: ...


# ---- URLs ----


def canonical_url(url: str, *, keep_www: bool = False) -> str:
    """One spelling per page: lower-case scheme and host, no "www.", no fragment, no tracking parameters, sorted
    parameters, no trailing slash except on the root. It is the key pages are matched by; with keep_www it is the
    address shown to readers (some sites only answer on www.). Raises ValueError for a malformed URL."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if not keep_www:
        host = host.removeprefix("www.")
    if ":" in host:  # an IPv6 address keeps its brackets
        host = f"[{host}]"
    default_port = {"http": 80, "https": 443}.get(scheme)
    port = f":{parts.port}" if parts.port and parts.port != default_port else ""
    params = sorted(
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_tracking(name.lower())
    )
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    return urlunsplit((scheme, f"{host}{port}", path, urlencode(params), ""))


def domain_of(url: str) -> str:
    return (urlsplit(url.strip()).hostname or "").lower().removeprefix("www.")


def _is_tracking(name: str) -> bool:
    return name.startswith(("utm_", "mc_")) or name in TRACKING_PARAMS


def is_blocked(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.lower()
    for entry in BLOCKED_DOMAINS:
        domain, _, prefix = entry.partition("/")
        if host == domain or host.endswith(f".{domain}"):
            if not prefix or path.startswith(f"/{prefix}"):
                return True
    return path.endswith(BLOCKED_EXTENSIONS)


def filter_hits(hits: Iterable[SearchHit], config: ResearchConfig, query: str = "") -> list[SearchHit]:
    """Deduplicated, allowed hits, best first: by original rank, then by how many query words the title and snippet
    share; at most max_urls_per_domain_section per site."""
    query_words = set(WORD.findall(query.lower()))
    candidates: dict[str, SearchHit] = {}
    for hit in hits:
        url = hit.url.strip()
        try:
            if urlsplit(url).scheme.lower() not in ("http", "https") or is_blocked(url):
                continue
            key = canonical_url(url)
        except ValueError:  # "http://x:99999/", "http://[bad/": one broken hit must not fail the section
            continue
        if key not in candidates or hit.rank < candidates[key].rank:
            candidates[key] = hit

    def overlap(hit: SearchHit) -> int:
        return len(query_words & set(WORD.findall(f"{hit.title} {hit.snippet}".lower())))

    def tier(hit: SearchHit) -> int:
        if not config.rank_by_source_quality:
            return 0
        return quality_tier(hit.url, config.trusted_domains, config.low_quality_domains)

    # trusted sites move up RANK_SHIFT places, weak ones down; on a tie the more trusted site comes first
    ranked = sorted(candidates.values(), key=lambda h: (h.rank - RANK_SHIFT * tier(h), -tier(h), -overlap(h), h.rank))
    per_domain: Counter[str] = Counter()
    kept: list[SearchHit] = []
    for hit in ranked:
        domain = domain_of(hit.url)
        if per_domain[domain] < config.max_urls_per_domain_section:
            per_domain[domain] += 1
            kept.append(hit)
    return kept


# ---- running a section's queries ----


def search_many(
    provider: SearchProvider,
    queries: Iterable[str],
    config: ResearchConfig,
    counters: MutableMapping[str, float] | None = None,
    *,
    budget: RunBudget | None = None,
    cache: DiskCache | None = None,
    recent: bool = False,
) -> list[SearchHit]:
    """Search the queries one after another and merge the hits with filter_hits().

    A query the provider cannot answer is skipped; SearchUnavailable is raised only when every query failed.
    BudgetExceeded is raised before a search that would pass max_total_searches."""
    counters = counters if counters is not None else {}
    unique = list(dict.fromkeys(q.strip() for q in queries if q.strip()))
    found: list[SearchHit] = []
    failed = 0
    for query in unique:
        key = f"search|{provider.name}|{int(recent)}|{config.results_per_query}|{query.lower()}"
        cached = cache.get(key) if cache is not None else None
        if cached is not None:
            found += [SearchHit.model_validate(h) for h in cached]
            continue
        if cache is not None and cache.frozen:  # the evaluation's frozen cache: no live search, no hits (not a failure)
            counters["frozen_misses"] = counters.get("frozen_misses", 0) + 1
            continue
        if budget is not None:
            budget.spend("searches")
        counters["searches"] = counters.get("searches", 0) + 1
        try:
            hits = provider.search(query, config.results_per_query, recent=recent)
        except SearchUnavailable:
            logger.warning("Search failed for %r on %s", query, provider.name)
            failed += 1
            continue
        if cache is not None and hits:
            cache.put(key, [h.model_dump() for h in hits])
        found += hits
    if unique and failed == len(unique):
        raise SearchUnavailable()
    return filter_hits(found, config, " ".join(unique))


# ---- providers ----


class _RetryingProvider:
    """Retries rate limits, timeouts and transient errors, then raises SearchUnavailable."""

    name = "base"

    def __init__(self, sleep: Callable[[float], None] = time.sleep, rng: Callable[[], float] = random.random) -> None:
        self._sleep = sleep
        self._rng = rng

    def search(self, query: str, max_results: int, recent: bool = False) -> list[SearchHit]:
        query = " ".join(query.split())
        if not query:
            return []
        error: Exception | None = None
        for attempt, wait in enumerate(RETRY_WAITS):
            try:
                return self._search_once(query, max_results, recent)
            except SearchUnavailable:
                raise
            except Exception as exc:  # rate limits, timeouts, HTTP and transport errors
                error = exc
                if attempt < len(RETRY_WAITS) - 1:
                    self._sleep(wait * (1 + JITTER * (2 * self._rng() - 1)))
        logger.warning("%s failed %d times on %r (%s)", self.name, len(RETRY_WAITS), query, type(error).__name__)
        raise SearchUnavailable() from error

    def _search_once(self, query: str, max_results: int, recent: bool) -> list[SearchHit]:
        raise NotImplementedError


class DdgsSearch(_RetryingProvider):
    """DuckDuckGo search through the ddgs package (free, no key)."""

    name = "ddgs"

    def __init__(self, client_factory: Callable[[], Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._client_factory = client_factory

    def _client(self) -> Any:
        if self._client_factory is not None:
            return self._client_factory()
        from ddgs import DDGS

        return DDGS(timeout=TIMEOUT_SECONDS)

    def _search_once(self, query: str, max_results: int, recent: bool) -> list[SearchHit]:
        try:
            with _one_ddgs_request_at_a_time():
                raw = self._client().text(
                    query, max_results=max_results, timelimit="y" if recent else None, backend="auto"
                )
        except Exception as exc:
            if "no results" in str(exc).lower():
                return []  # zero results is an answer, not an error
            raise
        return [
            SearchHit(url=item["href"], title=item.get("title") or "", snippet=item.get("body") or "", rank=rank)
            for rank, item in enumerate((i for i in raw or [] if i.get("href")), start=1)
        ]


class TavilySearch(_RetryingProvider):
    """Tavily's search API (needs TAVILY_API_KEY)."""

    name = "tavily"

    def __init__(self, api_key: str, client: httpx.Client | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._api_key = api_key
        self._client = client

    def _search_once(self, query: str, max_results: int, recent: bool) -> list[SearchHit]:
        payload: dict[str, Any] = {
            "query": query, "max_results": max_results, "search_depth": "basic",
            "include_raw_content": "text",  # each page's text, used when our own fetch of that page fails
        }  # fmt: skip
        if recent:
            payload["time_range"] = "year"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if self._client is not None:
            response = self._client.post(TAVILY_URL, headers=headers, json=payload, timeout=TIMEOUT_SECONDS)
        else:
            response = httpx.post(TAVILY_URL, headers=headers, json=payload, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        items = [i for i in response.json().get("results") or [] if i.get("url")]
        return [
            SearchHit(
                url=i["url"], title=i.get("title") or "", snippet=i.get("content") or "", rank=rank,
                page_text=str(i.get("raw_content") or "")[:MAX_PAGE_TEXT_CHARS],
            )
            for rank, i in enumerate(items, start=1)
        ]


SKIP_AFTER_FAILURES = 2  # a provider that failed this many queries in a row (after its own retries) ...
SKIP_SECONDS = 300.0  # ... is skipped for this long, while a later provider can answer


class FallbackSearch:
    """Tries the providers in order; the next one is used only when one raises SearchUnavailable.

    Each failure already cost the provider's own retries (about 7 s), so a provider that failed SKIP_AFTER_FAILURES
    queries in a row is skipped for SKIP_SECONDS and the next provider answers at once. The last provider is never
    skipped. One FallbackSearch serves one research run, so what it learns lasts for that run only."""

    def __init__(self, providers: list[SearchProvider], clock: Callable[[], float] = time.monotonic) -> None:
        if not providers:
            raise ValueError("FallbackSearch needs at least one provider")
        self.providers = providers
        self.name = "+".join(p.name for p in providers)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: Counter[int] = Counter()  # by position: two providers may share a name
        self._skip_until: dict[int, float] = {}

    def search(self, query: str, max_results: int, recent: bool = False) -> list[SearchHit]:
        last = len(self.providers) - 1
        for position, provider in enumerate(self.providers):
            if position < last and self._skipped(position):
                continue
            try:
                hits = provider.search(query, max_results, recent=recent)
            except SearchUnavailable:
                if position < last:
                    self._failed(position)
                    logger.warning("%s unavailable; using %s", provider.name, self.providers[position + 1].name)
                continue
            self._succeeded(position)
            return hits
        raise SearchUnavailable()

    def _skipped(self, position: int) -> bool:
        with self._lock:
            return self._clock() < self._skip_until.get(position, 0.0)

    def _failed(self, position: int) -> None:
        with self._lock:
            self._failures[position] += 1
            if self._failures[position] >= SKIP_AFTER_FAILURES:
                self._failures[position] = 0
                self._skip_until[position] = self._clock() + SKIP_SECONDS
                logger.warning("%s failed %d queries in a row; skipping it for %.0f s",
                               self.providers[position].name, SKIP_AFTER_FAILURES, SKIP_SECONDS)  # fmt: skip

    def _succeeded(self, position: int) -> None:
        with self._lock:
            self._failures.pop(position, None)


class WikipediaSearch(_RetryingProvider):
    """English Wikipedia's search API (free, no key). A reference source, used next to web search, never instead."""

    name = "wikipedia"
    URL = "https://en.wikipedia.org/w/api.php"

    def __init__(self, client: httpx.Client | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._client = client

    def _search_once(self, query: str, max_results: int, recent: bool) -> list[SearchHit]:
        from app.tools.reader import user_agent  # the reader names the project and its contact (Wikipedia asks)

        params = {"action": "query", "list": "search", "srsearch": query, "srlimit": max_results, "format": "json",
                  "srprop": "snippet"}  # fmt: skip
        get = self._client.get if self._client is not None else httpx.get
        response = get(self.URL, params=params, headers={"User-Agent": user_agent()}, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        items = (response.json().get("query") or {}).get("search") or []
        return [
            SearchHit(
                url="https://en.wikipedia.org/wiki/" + str(item["title"]).replace(" ", "_"),
                title=str(item["title"]),
                snippet=re.sub(r"<[^>]+>", "", str(item.get("snippet") or "")),
                rank=rank,
            )
            for rank, item in enumerate((i for i in items if i.get("title")), start=1)
        ]


class SupplementedSearch:
    """The main provider's hits plus a few from extra providers (Wikipedia), placed after the main provider's top
    hits. An extra provider that fails is skipped silently: it can only add pages, never cost the section any."""

    def __init__(self, main: SearchProvider, extras: list[SearchProvider], per_extra: int = 2, start_rank: int = 4):
        self.main = main
        self.extras = extras
        self.per_extra = per_extra
        self.start_rank = start_rank
        self.name = "+".join([main.name, *(e.name for e in extras)])

    def search(self, query: str, max_results: int, recent: bool = False) -> list[SearchHit]:
        hits = list(self.main.search(query, max_results, recent=recent))
        for extra in self.extras:
            try:
                found = extra.search(query, self.per_extra, recent=recent)
            except Exception:  # noqa: BLE001 - SearchUnavailable or anything else: the main hits are enough
                logger.info("%s gave no results for %r", extra.name, query)
                continue
            hits += [h.model_copy(update={"rank": self.start_rank + n}) for n, h in enumerate(found[: self.per_extra])]
        return hits


def default_search_provider(cfg: Settings | None = None) -> SearchProvider:
    """SEARCH_PROVIDER first; the other provider as fallback when it can be used (Tavily needs TAVILY_API_KEY).
    Wikipedia is added next to it unless SEARCH_EXTRA_SOURCES is empty."""
    cfg = cfg or settings
    key = cfg.tavily_api_key.strip()
    ddgs: SearchProvider = DdgsSearch()
    tavily: SearchProvider | None = TavilySearch(key) if key else None
    if cfg.search_provider == "tavily":
        if tavily is None:
            raise ValueError("SEARCH_PROVIDER is tavily, but TAVILY_API_KEY is empty in .env")
        main: SearchProvider = FallbackSearch([tavily, ddgs])
    else:
        main = FallbackSearch([ddgs, tavily]) if tavily else FallbackSearch([ddgs])
    extras = [WikipediaSearch()] if "wikipedia" in cfg.search_extra_sources.lower() else []
    return SupplementedSearch(main, extras) if extras else main


_ddgs_lock = threading.Lock()
_ddgs_last_at = 0.0


@contextmanager
def _one_ddgs_request_at_a_time() -> Iterator[None]:
    global _ddgs_last_at
    with _ddgs_lock:
        wait = _ddgs_last_at + DDGS_GAP_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            yield
        finally:
            _ddgs_last_at = time.monotonic()
