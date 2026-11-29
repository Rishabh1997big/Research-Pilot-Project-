"""RA8 (tracker T04, T08): the research pipeline of one section: queries, search, reading, rounds.

    result = research_section(state, "s2", deps)     # SectionResearch: the section, new sources, metrics, ...

Steps, per round (at most max_search_rounds):
1. gen_queries: up to queries_per_section queries from the cheap LLM (deduplicated, never a query already used,
   years removed unless the topic names one: the model's years are often out of date). If the LLM fails:
   "<topic> <title>", "<title> <subtopic 1>", "<topic> <subtopic 2> statistics". Round 2 asks for broader wording.
2. search: search_many() with recent=time_sensitive; URLs the user excluded and URLs this section already tried are
   dropped. No hits at all: one more set of broader queries in the same round. SearchUnavailable: warning
   search_unavailable and the section goes to the no-evidence path; the run goes on.
3. read: up to max_pages_per_section candidates in ranked order, fetch_concurrency at a time, at most
   max_urls_per_domain_section pages per site. Each usable page that is not a copy of another page is split into
   paragraphs, the relevant passages are picked, passages that try to instruct the model are dropped, and the page is
   registered (it gets its source id only now). page_read is emitted for every attempt. Reading stops early once
   target_sources_per_section new sources have passages. Cancellation and the time budget are checked between pages.
4. decide: at least enough_sources_per_section sources (or the last round) -> writing; else another round with broader
   queries. Fewer than min_sources_per_section after the last round: no_info (fixed text, warning
   no_reliable_information). Exactly one source gives the warning single_source.
Then, for time-sensitive topics, passages from pages published in the last 24 months come first, and if one site
supplies more than max_domain_share_report of the section's sources, up to 2 more pages from other sites are read.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from langchain_core.messages import HumanMessage

from app.agents.research import events, prefetch
from app.agents.research.budgets import RunBudget
from app.agents.research.deps import Deps
from app.agents.research.errors import BudgetExceeded, LLMOutputError, LLMUnavailable, SearchUnavailable
from app.agents.research.prompts import BROADER_QUERIES, NO_INFO_TEXT, QUERY_PROMPT
from app.agents.research.registry import registry_for
from app.agents.research.schemas import OutlineItem, PageResult, Passage, QueryList, SearchHit, SectionState
from app.agents.research.state import text_hash
from app.tools.passages import drop_injection, pick_passages, split_paragraphs, terms
from app.tools.reader import SEARCH_TEXT_STATUSES, ContentDeduper, fetch_page, page_from_search_text
from app.tools.search import canonical_url, domain_of, search_many

logger = logging.getLogger(__name__)

YEAR = re.compile(r"\b(?:19|20)\d{2}(?:\s*[-–]\s*(?:19|20)\d{2})?\b")
OPERATORS = re.compile(r"[\"“”]|\b(?:site|intitle|inurl|filetype):\S*", re.IGNORECASE)
MAX_QUERY_WORDS = 12
RECENT_DAYS = 730  # 24 months
EXTRA_DIVERSITY_PAGES = 2


@dataclass
class SectionResearch:
    """What research_section() produced: the section and everything the graph state must learn from it."""

    section: SectionState
    run_id: str
    query: str = ""  # what passages are scored against (BM25 keywords)
    question: str = ""  # what the passage scorer judges relevance against: the section's title and goal
    query_question: str = ""  # the same section worded like a search query (title, subtopics, queries)
    sources: dict[str, dict] = field(default_factory=dict)  # new Source dicts
    counters: dict[str, int] = field(default_factory=dict)  # sources_counter, passages_counter
    metrics: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    fetched: set[str] = field(default_factory=set)  # canonical URLs fetched in this pass
    published: dict[str, str | None] = field(default_factory=dict)  # source id -> publication date
    budget_hit: bool = False  # the run ran out of time or calls during this section
    lock: threading.Lock = field(default_factory=threading.Lock)

    def count(self, name: str, amount: float = 1) -> None:
        with self.lock:
            self.metrics[name] = self.metrics.get(name, 0) + amount


_dedupers: dict[str, ContentDeduper] = {}
_dedupers_lock = threading.Lock()


def deduper_for(run_id: str) -> ContentDeduper:
    with _dedupers_lock:
        return _dedupers.setdefault(run_id, ContentDeduper())


def forget_deduper(run_id: str) -> None:
    with _dedupers_lock:
        _dedupers.pop(run_id, None)


def outline_item(state: dict, section_id: str) -> OutlineItem:
    item = next(i for i in state.get("outline", []) if i["section_id"] == section_id)
    return OutlineItem.model_validate(item)


def research_section(state: dict, section_id: str, deps: Deps, *, rounds: int | None = None) -> SectionResearch:
    """Run the search rounds of one section. `rounds` runs that many extra rounds on top of the ones already done
    (a change request asks for one); None means up to max_search_rounds."""
    run_id = state["run_id"]
    config = deps.config
    item = outline_item(state, section_id)
    raw = state.get("sections", {}).get(section_id)
    section = SectionState.model_validate(raw) if raw else SectionState(section_id=section_id)
    section.status = "researching"
    budget = deps.budget(state)
    topic = state.get("clean_topic") or state["topic"]
    work = SectionResearch(section=section, run_id=run_id, question=f"{item.title}: {item.goal}")
    skip = {canonical_url(u) for u in [*section.candidate_urls, *section.excluded_urls]}
    start_sources = _source_count(section)
    target = start_sources + config.target_sources_per_section
    last_round = section.search_rounds + rounds if rounds is not None else config.max_search_rounds

    events.emit(run_id, events.SECTION_STARTED, section_id=section_id)
    unavailable = False
    try:
        while section.search_rounds < last_round:
            section.search_rounds += 1
            broader = section.search_rounds > 1
            try:
                hits = _search_round(item, topic, broader, section, state, deps, budget, work, skip)
            except SearchUnavailable:
                unavailable = True
                work.warnings.append("search_unavailable")
                events.emit(run_id, events.WARNING, code="search_unavailable", message="Web search is unavailable",
                            section_id=section_id)  # fmt: skip
                break
            events.emit(run_id, events.SEARCH_DONE, section_id=section_id, hits=len(hits))
            section.candidate_urls += [h.url for h in hits if h.url not in section.candidate_urls]
            skip |= {canonical_url(h.url) for h in hits}
            work.query = query_text(item, section)
            work.query_question = query_question(item, section)
            _read(hits, state, deps, budget, work, target, config.max_pages_per_section)
            if rounds is None:  # a normal run: B3, a thin section uses its next round before writing
                if _source_count(section) >= max(config.min_sources_per_section, config.enough_sources_per_section):
                    break
            elif _source_count(section) - start_sources >= config.min_sources_per_section:  # a change request
                break
    except BudgetExceeded:
        # Finish this section with what it has; sections that have not started are skipped by their workers.
        work.budget_hit = True
        work.warnings.append("budget_exceeded")
        events.emit(run_id, events.WARNING, code="budget_exceeded", message="Time or cost limit reached",
                    section_id=section_id)  # fmt: skip

    if _source_count(section) < config.min_sources_per_section:
        section.status = "no_info"
        section.raw_text = NO_INFO_TEXT
        section.content_hash = text_hash(NO_INFO_TEXT)
        section.cited_source_ids = []
        work.warnings.append("no_reliable_information")
        if not unavailable:
            events.emit(run_id, events.WARNING, code="no_reliable_information",
                        message="No reliable information found", section_id=section_id)  # fmt: skip
    else:
        if not work.budget_hit and rounds != 0:  # "shorten" (0 extra rounds) promises no new searching or reading
            try:
                _diversify(state, deps, budget, work)
            except BudgetExceeded:
                work.budget_hit = True
                work.warnings.append("budget_exceeded")
        if state.get("time_sensitive"):
            _recent_first(work, deps)
        if _source_count(section) == 1:
            work.warnings.append("single_source")

    section.warnings = list(dict.fromkeys([*section.warnings, *work.warnings]))
    work.counters = registry_for(run_id, state).counters()
    return work


def gen_queries(
    item: OutlineItem,
    topic: str,
    previous: list[str],
    instructions: str,
    broader: bool,
    deps: Deps,
    budget: RunBudget | None,
) -> list[str]:
    n = deps.config.queries_per_section
    note = " ".join(x for x in (instructions.strip(), BROADER_QUERIES if broader else "") if x)
    prompt = QUERY_PROMPT.format(
        n=n, topic=topic, title=item.title, goal=item.goal, subtopics=", ".join(item.subtopics),
        instructions=note, previous="; ".join(previous) or "none",
    )  # fmt: skip
    try:
        proposed = deps.llm.structured_call("cheap", QueryList, [HumanMessage(prompt)], budget=budget).queries
    except (LLMOutputError, LLMUnavailable):
        logger.info("Query generation failed for %s; using fallback queries", item.section_id)
        proposed = []
    queries = clean_queries(proposed, topic, previous, n)
    return queries or clean_queries(fallback_queries(item, topic), topic, previous, n)


def fallback_queries(item: OutlineItem, topic: str) -> list[str]:
    subtopics = [*item.subtopics, "", ""]
    return [f"{topic} {item.title}", f"{item.title} {subtopics[0]}", f"{topic} {subtopics[1]} statistics"]


def clean_queries(queries: list[str], topic: str, previous: list[str], n: int) -> list[str]:
    """Trimmed queries without operators, quotes, years (unless the topic has one) or repeats; at most n."""
    seen = {q.lower() for q in previous}
    keep_years = bool(YEAR.search(topic))
    out: list[str] = []
    for query in queries:
        text = OPERATORS.sub(" ", str(query))
        if not keep_years:
            text = YEAR.sub(" ", text)
        text = " ".join(text.split()[:MAX_QUERY_WORDS])
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out[:n]


def query_text(item: OutlineItem, section: SectionState) -> str:
    """What passages are scored against: the section's title, goal, subtopics and queries."""
    return " ".join([item.title, item.goal, *item.subtopics, *section.queries])


def query_question(item: OutlineItem, section: SectionState) -> str:
    """The section worded like a search query for the cross-encoder: its title, subtopics and queries (B6)."""
    return f"{item.title}: {'; '.join([*item.subtopics, *section.queries])}"[:400]


# ---- internals ----


def _search_round(
    item: OutlineItem,
    topic: str,
    broader: bool,
    section: SectionState,
    state: dict,
    deps: Deps,
    budget: RunBudget,
    work: SectionResearch,
    skip: set[str],
) -> list[SearchHit]:
    """One round of searching; when the queries find nothing, one more try with broader queries."""
    hits: list[SearchHit] = []
    if not broader and not section.queries and not section.instructions:
        ready = prefetch.take(work.run_id, item)  # searched while the outline was being read
        if ready is not None:
            section.queries += [q for q in ready.queries if q not in section.queries]
            for name, amount in ready.counters.items():
                work.count(name, amount)
            work.count("prefetched_sections")
            hits = on_topic_wikipedia([h for h in ready.hits if canonical_url(h.url) not in skip], topic)
            if hits:
                return hits
    for attempt in range(2):
        queries = gen_queries(item, topic, section.queries, section.instructions, broader or attempt > 0, deps, budget)
        section.queries += [q for q in queries if q not in section.queries]
        if not queries:
            break
        found = search_many(
            deps.search, queries, deps.config, work.metrics, budget=budget, cache=deps.search_cache,
            recent=bool(state.get("time_sensitive")),
        )  # fmt: skip
        hits = on_topic_wikipedia([h for h in found if canonical_url(h.url) not in skip], topic)
        if hits:
            break
    return hits


def on_topic_wikipedia(hits: list[SearchHit], topic: str) -> list[SearchHit]:
    """`hits` without Wikipedia articles whose title shares no word with the report's topic (B6).

    Wikipedia's search answers loosely: a cybersecurity outlook query brought "Economic policy of the first Trump
    administration" and "Strategy&". Words are compared on their first 5 letters (plurals match); numbers do not count.
    Section titles are not used: their words are generic ("strategic", "outlook"). Other sites are never dropped."""
    wanted = {w[:5] for w in terms(topic) if not w.isdigit()}
    kept = []
    for hit in hits:
        if domain_of(hit.url).endswith("wikipedia.org"):
            article = hit.title.replace(" - Wikipedia", "")
            if not {w[:5] for w in terms(article) if not w.isdigit()} & wanted:
                logger.info("Skipping unrelated Wikipedia article %r", article[:80])
                continue
        kept.append(hit)
    return kept


def _read(
    hits: list[SearchHit], state: dict, deps: Deps, budget: RunBudget, work: SectionResearch, target: int, limit: int
) -> None:
    """Fetch and use candidates in ranked order until `target` sources, `limit` pages or no candidates are left."""
    config = deps.config
    section = work.section
    per_domain: Counter[str] = Counter(domain_of(u) for u in work.fetched)
    queue = list(hits)
    fetched = 0
    while queue and fetched < limit and _source_count(section) < target:
        batch: list[SearchHit] = []
        while queue and len(batch) < config.fetch_concurrency and fetched + len(batch) < limit:
            hit = queue.pop(0)
            domain = domain_of(hit.url)
            if per_domain[domain] >= config.max_urls_per_domain_section or canonical_url(hit.url) in work.fetched:
                continue
            per_domain[domain] += 1
            batch.append(hit)
        if not batch:
            break
        budget.check()
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            results = list(pool.map(lambda hit: _fetch_or_limit(hit, deps, budget, work), batch))
        fetched += len(batch)
        for result in results:
            if isinstance(result, PageResult):
                _use_page(result, state, deps, work)
        if any(isinstance(result, BudgetExceeded) for result in results):
            raise BudgetExceeded()  # after keeping the pages that were fetched before the limit
        budget.check()


def _fetch_or_limit(
    hit: SearchHit, deps: Deps, budget: RunBudget, work: SectionResearch
) -> PageResult | BudgetExceeded:
    try:
        page = _fetch(hit.url, deps, budget, work)
    except BudgetExceeded as exc:
        return exc
    if page.status in SEARCH_TEXT_STATUSES and hit.page_text:
        copy = page_from_search_text(hit.url, hit.title, hit.page_text, deps.config)
        if copy is not None:
            work.count("pages_from_search_text")
            return copy
    return page


def _fetch(url: str, deps: Deps, budget: RunBudget, work: SectionResearch) -> PageResult:
    ready = prefetch.page(work.run_id, url)  # downloaded while the outline was being read (already counted)
    if ready is not None:
        work.count("prefetched_pages")
        return ready
    counters: dict[str, float] = {}
    page = fetch_page(url, deps.config, fetcher=deps.fetcher, cache=deps.page_cache, budget=budget, counters=counters)
    for name, amount in counters.items():
        work.count(name, amount)
    return page


def _use_page(page: PageResult, state: dict, deps: Deps, work: SectionResearch) -> None:
    section = work.section
    work.fetched.add(canonical_url(page.url))
    events.emit(work.run_id, events.PAGE_READ, section_id=section.section_id, url=page.url, status=page.status)
    work.count("pages_ok" if page.status == "ok" else "pages_failed")
    if page.status != "ok":
        work.count(f"pages_failed.{page.status}")  # why pages fail (blocked, timeout, paywall...), per run
    if page.status != "ok" or deduper_for(work.run_id).is_duplicate(page):
        return
    paragraphs = split_paragraphs(page.text, deps.config)
    passages = pick_passages(
        paragraphs, work.query, deps.config, title=page.title, scorer=deps.passage_scorer, question=work.question,
        query_question=work.query_question,
    )  # fmt: skip
    passages = drop_injection(passages, run_id=work.run_id, url=page.final_url)
    registry = registry_for(work.run_id, state)
    source_id, new_passages, update = registry.register(page, section.section_id, passages, now=deps.clock.now())
    if source_id is None:
        return
    work.sources.update(update.get("sources", {}))
    if update.get("created"):
        work.count("sources")
    work.published[source_id] = page.published
    section.passages += [Passage.model_validate(p) for p in new_passages]
    work.count("passages", len(new_passages))


def _source_count(section: SectionState) -> int:
    return len({p.source_id for p in section.passages})


def _diversify(state: dict, deps: Deps, budget: RunBudget, work: SectionResearch) -> None:
    """If one site supplies too large a share of the section's sources, read up to 2 more pages from other sites."""
    section = work.section
    sources = {**state.get("sources", {}), **work.sources}
    ids = {p.source_id for p in section.passages}
    domains = Counter(sources[s]["domain"] for s in ids if s in sources)
    if len(ids) < 2 or not domains:
        return
    top, count = domains.most_common(1)[0]
    if count / len(ids) <= deps.config.max_domain_share_report:
        return
    excluded = {canonical_url(u) for u in section.excluded_urls}  # "replace sources" and weak sources stay out
    unread = [
        SearchHit(url=u, rank=n)
        for n, u in enumerate(section.candidate_urls, start=1)
        if domain_of(u) != top and canonical_url(u) not in work.fetched and canonical_url(u) not in excluded
    ]
    if unread:
        target = _source_count(section) + EXTRA_DIVERSITY_PAGES
        _read(unread, state, deps, budget, work, target, EXTRA_DIVERSITY_PAGES)


def _recent_first(work: SectionResearch, deps: Deps) -> None:
    """Passages from pages published in the last 24 months first (newest first); the others keep their order."""
    cutoff = deps.clock.now() - timedelta(days=RECENT_DAYS)

    def key(passage: Passage) -> tuple[int, float]:
        date = _parse_date(work.published.get(passage.source_id))
        return (0, -date.timestamp()) if date is not None and date >= cutoff else (1, 0.0)

    work.section.passages = sorted(work.section.passages, key=key)


def _parse_date(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value[:10]).replace(tzinfo=UTC) if value else None
    except ValueError:
        return None
