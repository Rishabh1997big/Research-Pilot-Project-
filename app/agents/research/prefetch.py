"""Step 2: research the outline while the person is still reading it.

    prefetch.start(state, deps, outline)     # outline gate, just before it pauses for approval
    entry = prefetch.take(run_id, item)      # a section's first search round: its queries and search hits, or None
    page = prefetch.page(run_id, url)        # a page that was already downloaded, or None
    prefetch.forget(run_id)                  # when the run ends

People spend 10 to 60 seconds reviewing an outline. During that pause each section's first round is done in the
background: search queries (one cheap AI call), the search, and downloading the best pages (the same choice of pages
the section makes: ranked order, at most max_urls_per_domain_section per site). After approval a section whose title,
goal and subtopics are unchanged takes the results; an edited or new section is researched normally. A section that
starts while its prefetch is still running waits for it instead of doing the same work twice. Searches and page
downloads count against the run's budget exactly as before, and a cancelled run stops prefetching.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from app.agents.research.budgets import is_cancel_requested
from app.agents.research.errors import BudgetExceeded
from app.agents.research.schemas import OutlineItem, PageResult, SearchHit

logger = logging.getLogger(__name__)

WAIT_SECONDS = 60.0  # how long an approved section waits for its unfinished prefetch before researching itself
_executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="prefetch")


@dataclass
class Prefetched:
    signature: tuple[str, str, tuple[str, ...]]
    queries: list[str] = field(default_factory=list)
    hits: list[SearchHit] = field(default_factory=list)
    pages: dict[str, PageResult] = field(default_factory=dict)  # canonical URL -> page (ok or not)
    counters: dict[str, float] = field(default_factory=dict)  # searches, fetches: added to the section's metrics
    done: threading.Event = field(default_factory=threading.Event)
    taken: bool = False


_runs: dict[str, dict[str, Prefetched]] = {}
_lock = threading.Lock()


def signature(item: OutlineItem) -> tuple[str, str, tuple[str, ...]]:
    return (item.title.strip().lower(), item.goal.strip().lower(), tuple(s.strip().lower() for s in item.subtopics))


def start(state: dict[str, Any], deps: Any, outline: list[dict[str, Any]]) -> None:
    """Start prefetching every section of `outline` that is not already prefetched with the same content."""
    if not getattr(deps.config, "prefetch_during_outline", False) or not outline:
        return
    run_id = state["run_id"]
    for raw in outline:
        try:
            item = OutlineItem.model_validate(raw)
        except ValueError:
            continue
        sig = signature(item)
        with _lock:
            sections = _runs.setdefault(run_id, {})
            existing = sections.get(item.section_id)
            if existing is not None and existing.signature == sig:
                continue  # the node runs again when it resumes: never prefetch the same section twice
            entry = sections[item.section_id] = Prefetched(signature=sig)
        _executor.submit(_prefetch_section, dict(state), deps, item, entry)


def take(run_id: str, item: OutlineItem) -> Prefetched | None:
    """The finished prefetch of this section (waiting for it if it is still running), or None when there is none, its
    content changed, it failed, or it was already taken."""
    with _lock:
        entry = _runs.get(run_id, {}).get(item.section_id)
    if entry is None or entry.signature != signature(item):
        return None
    if not entry.done.wait(WAIT_SECONDS):
        logger.info("Prefetch of %s/%s is still running; researching without it", run_id, item.section_id)
        return None
    with _lock:
        if entry.taken or not entry.queries:
            return None
        entry.taken = True
    return entry


def page(run_id: str, url: str) -> PageResult | None:
    """A page this run already downloaded while the outline was open."""
    from app.tools.search import canonical_url

    key = canonical_url(url)
    with _lock:
        for entry in _runs.get(run_id, {}).values():
            if key in entry.pages:
                return entry.pages[key]
    return None


def forget(run_id: str) -> None:
    with _lock:
        _runs.pop(run_id, None)


def _prefetch_section(state: dict[str, Any], deps: Any, item: OutlineItem, entry: Prefetched) -> None:
    from app.agents.research.nodes.section import gen_queries
    from app.llm.usage import track_usage
    from app.tools.reader import fetch_page
    from app.tools.search import canonical_url, domain_of, search_many

    run_id, config = state["run_id"], deps.config
    try:
        budget = deps.budget(state)
        topic = state.get("clean_topic") or state["topic"]
        with track_usage() as usage:  # the AI call is counted in the run's metrics, like every other call
            queries = gen_queries(item, topic, [], "", False, deps, budget)
        counters: dict[str, float] = {k: v for k, v in usage.as_metrics().items() if v}
        entry.counters = counters
        if not queries or is_cancel_requested(run_id):
            return
        hits = search_many(
            deps.search, queries, config, counters, budget=budget, cache=deps.search_cache,
            recent=bool(state.get("time_sensitive")),
        )  # fmt: skip
        chosen: list[SearchHit] = []
        per_site: Counter[str] = Counter()
        for hit in hits:  # the pages the section would read first
            if len(chosen) >= config.max_pages_per_section:
                break
            if per_site[domain_of(hit.url)] < config.max_urls_per_domain_section:
                per_site[domain_of(hit.url)] += 1
                chosen.append(hit)

        def fetch(hit: SearchHit) -> tuple[str, PageResult | None]:
            if is_cancel_requested(run_id):
                return hit.url, None
            try:
                return hit.url, fetch_page(hit.url, config, fetcher=deps.fetcher, cache=deps.page_cache, budget=budget,
                                           counters=counters)  # fmt: skip
            except BudgetExceeded:
                return hit.url, None

        with ThreadPoolExecutor(max_workers=max(1, config.fetch_concurrency)) as pool:
            fetched = list(pool.map(fetch, chosen))
        entry.queries, entry.hits, entry.counters = queries, hits, counters
        entry.pages = {canonical_url(url): result for url, result in fetched if result is not None}
        logger.info("Prefetched %s/%s: %d queries, %d hits, %d pages", run_id, item.section_id, len(queries),
                    len(hits), len(entry.pages))  # fmt: skip
    except Exception:  # fail soft: the section simply researches itself after approval
        logger.warning("Prefetch of %s/%s failed; the section will research itself", run_id, item.section_id,
                       exc_info=True)  # fmt: skip
    finally:
        entry.done.set()
