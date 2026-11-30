"""E3 (B2, part 1): citation validity: do the report's links work, and do the cited pages support the sentences?

    pages = page_finder(research_cache_dir=RESEARCH_CACHE_DIR)          # research cache first, then a cached fetch
    result = citation_validity(report, pages, judge)                    # judge: eval.judge.Judge
    result.score, result.score_checked, result.counts, result.citations

A citation is one (sentence, source id) pair: a sentence citing [2, 5] is two citations. For each one:
(a) the link: check_url (app/tools/urlcheck.py), each URL once per run and cached in eval/cache/urls/; "ok" passes,
    "blocked" (the site refuses automated requests) is counted apart, "broken" and "timeout" fail;
(b) the page: the judge reads the sentence and a fixed-length excerpt of the cited page and answers yes, partial or
    no; only "yes" passes. One sentence and one page per call.

Status of each citation, in this order:
    fail      the source id is not in the report, or the link is broken or timed out (not judged: it fails anyway)
    no_page   no page text anywhere (counted apart)
    error     the judge gave no valid answer: the citation is null, with the reason (left out of both scores)
    blocked   the link is blocked (counted apart; the verdict is still recorded when the page text is known)
    pass      link ok and verdict "yes"
    fail      link ok and verdict "partial" or "no"

score         = pass / (all citations - error)
score_checked = pass / (all citations - error - blocked - no_page)   (only citations that could be fully checked)
Both are None when nothing is left to divide by. JudgeLimitReached is not caught: the run saves and stops.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from eval.config import CACHE_DIR
from eval.judge import Judge
from eval.metrics.report_metrics import cited_numbers, plain_text, sentences
from eval.prompts import CITATION_SUPPORT

URL_CACHE_DIR = CACHE_DIR / "urls"
FETCH_CACHE_DIR = CACHE_DIR / "pages"
PAGE_MAX_CHARS = 6000  # the page excerpt sent with each sentence
WINDOW_STEP = 1500  # excerpt candidates start every WINDOW_STEP characters
WORD = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset("the a an and or of to in on for with by as at from is are was were be that this its it".split())

UrlStatus = Literal["ok", "broken", "blocked", "timeout"]
Status = Literal["pass", "fail", "blocked", "no_page", "error"]
PageOrigin = Literal["research_cache", "fetched", "none"]


class SupportAnswer(BaseModel):
    verdict: Literal["yes", "partial", "no"]
    reason: str = Field(min_length=1, max_length=300)


class Citation(BaseModel):
    section_id: str
    sentence: str  # without citation markers
    source_id: int
    url: str | None
    link: UrlStatus | None  # None: no such source
    page_source: PageOrigin
    verdict: Literal["yes", "partial", "no"] | None = None
    status: Status
    passed: bool | None  # None for "error": the citation has no value
    reason: str = ""


class CitationValidity(BaseModel):
    score: float | None
    score_checked: float | None
    counts: dict[str, int]  # citations, pass, fail, blocked, no_page, error, page_research_cache, page_fetched, ...
    citations: list[Citation]
    judge_model: str
    prompt_version: str
    errors: list[str] = Field(default_factory=list)  # one line per citation with no value


@dataclass
class PageText:
    text: str
    origin: PageOrigin


PageFinder = Callable[[str], PageText | None]


class UrlChecker:
    """check_url once per URL per run, remembered in eval/cache/urls/ so a re-run makes no request."""

    def __init__(self, check: Callable[[str], UrlStatus], cache_dir: Path | str = URL_CACHE_DIR) -> None:
        from app.tools.cache import DiskCache

        self.check = check
        self.cache = DiskCache(Path(cache_dir), ttl_hours=0)  # ttl 0: entries never expire (a frozen evaluation)
        self.seen: dict[str, UrlStatus] = {}
        self.requests = 0
        self.cache_hits = 0

    def __call__(self, url: str) -> UrlStatus:
        if url in self.seen:
            return self.seen[url]
        cached = self.cache.get(f"url|{url}")
        if cached in ("ok", "broken", "blocked", "timeout"):
            self.cache_hits += 1
            status: UrlStatus = cached
        else:
            self.requests += 1
            status = self.check(url)
            self.cache.put(f"url|{url}", status)
        self.seen[url] = status
        return status


def default_check() -> Callable[[str], UrlStatus]:
    """check_url with the research config (SSRF-safe, private addresses blocked). Scripts only: it uses the network."""
    from app.agents.research.config import ResearchConfig
    from app.tools.urlcheck import check_url

    config = ResearchConfig.from_env()
    return lambda url: check_url(url, config)


def page_finder(
    research_cache_dir: Path | str | None,
    fetch_cache_dir: Path | str = FETCH_CACHE_DIR,
    fetch: bool = True,
) -> PageFinder:
    """Page text for a URL: first the research cache the run used (the pages the agent read), then a fetch through
    the app's reader (robots, SSRF guard, limits), cached in eval/cache/pages/. None when neither has text."""
    from app.agents.research.config import ResearchConfig
    from app.tools.cache import DiskCache
    from app.tools.reader import READER_VERSION, HttpFetcher, fetch_page
    from app.tools.search import canonical_url

    research = DiskCache(Path(research_cache_dir), mode="readonly") if research_cache_dir else None
    fetched = DiskCache(Path(fetch_cache_dir), ttl_hours=0)
    config = ResearchConfig.from_env() if fetch else None
    fetcher = HttpFetcher(config) if config is not None else None

    def find(url: str) -> PageText | None:
        key = f"page|v{READER_VERSION}|{canonical_url(url)}"
        if research is not None:
            value = research.get(key)
            if isinstance(value, dict) and value.get("status") == "ok" and value.get("text"):
                return PageText(value["text"], "research_cache")
        if config is None:
            return None
        try:
            page = fetch_page(url, config, fetcher=fetcher, cache=fetched)
        except Exception:  # fail soft: a page that cannot be read is "no page"
            return None
        return PageText(page.text, "fetched") if page.status == "ok" and page.text else None

    return find


def citation_validity(
    report: dict[str, Any],
    pages: PageFinder,
    judge: Judge,
    check: Callable[[str], UrlStatus] | None = None,
    url_cache_dir: Path | str = URL_CACHE_DIR,
) -> CitationValidity:
    links = check if isinstance(check, UrlChecker) else UrlChecker(check or default_check(), url_cache_dir)
    urls = {int(s["id"]): s.get("url") for s in report.get("sources", [])}
    page_memo: dict[str, PageText | None] = {}
    citations: list[Citation] = []
    for section in report.get("sections", []):
        for raw in sentences(section.get("text", "")):
            text = plain_text(raw)
            for source_id in dict.fromkeys(cited_numbers(raw)):  # [2, 5] -> 2 and 5, each once
                citations.append(_one(section["section_id"], text, source_id, urls, links, pages, page_memo, judge))

    counts = Counter(c.status for c in citations)
    counts.update(f"page_{c.page_source}" for c in citations)
    counts["citations"] = len(citations)
    valued = len(citations) - counts["error"]
    checked = valued - counts["blocked"] - counts["no_page"]
    return CitationValidity(
        score=round(counts["pass"] / valued, 4) if valued else None,
        score_checked=round(counts["pass"] / checked, 4) if checked else None,
        counts={k: counts.get(k, 0) for k in ("citations", "pass", "fail", "blocked", "no_page", "error")}
        | {k: v for k, v in counts.items() if k.startswith("page_")},
        citations=citations,
        judge_model=judge.model_name,
        prompt_version=CITATION_SUPPORT.version,
        errors=[f"{c.section_id} [{c.source_id}]: {c.reason}" for c in citations if c.status == "error"],
    )


def _one(
    section_id: str,
    sentence: str,
    source_id: int,
    urls: dict[int, str | None],
    links: UrlChecker,
    pages: PageFinder,
    page_memo: dict[str, PageText | None],
    judge: Judge,
) -> Citation:
    base = {"section_id": section_id, "sentence": sentence, "source_id": source_id}
    url = urls.get(source_id)
    if not url:
        return Citation(**base, url=None, link=None, page_source="none", status="fail", passed=False,
                        reason=f"no source [{source_id}] in the report")  # fmt: skip
    link = links(url)
    if link in ("broken", "timeout"):
        return Citation(**base, url=url, link=link, page_source="none", status="fail", passed=False,
                        reason=f"link {link}; not judged")  # fmt: skip
    if url not in page_memo:
        page_memo[url] = pages(url)
    page = page_memo[url]
    if page is None:
        return Citation(**base, url=url, link=link, page_source="none", status="no_page", passed=False,
                        reason="no page text in the research cache or from a fetch")  # fmt: skip
    prompt = CITATION_SUPPORT.render(sentence=sentence, page=excerpt(page.text, sentence))
    answer = judge.ask(CITATION_SUPPORT.kind, CITATION_SUPPORT.version, prompt, SupportAnswer)
    if answer is None:
        return Citation(**base, url=url, link=link, page_source=page.origin, status="error", passed=None,
                        reason=judge.last_error or "no valid judge answer")  # fmt: skip
    if link == "blocked":
        return Citation(**base, url=url, link=link, page_source=page.origin, verdict=answer.verdict,
                        status="blocked", passed=False, reason=answer.reason)  # fmt: skip
    ok = answer.verdict == "yes"
    return Citation(**base, url=url, link=link, page_source=page.origin, verdict=answer.verdict,
                    status="pass" if ok else "fail", passed=ok, reason=answer.reason)  # fmt: skip


def excerpt(page: str, sentence: str, size: int = PAGE_MAX_CHARS) -> str:
    """A fixed-length window of the page: the one sharing the most words with the sentence (first window on a tie),
    so a supporting passage deep in a long page is still seen. Deterministic, so the judge cache stays valid."""
    if len(page) <= size:
        return page
    wanted = {w for w in WORD.findall(sentence.lower()) if w not in STOPWORDS}
    best_start, best_score = 0, -1
    last = len(page) - size
    for start in [*range(0, last, WINDOW_STEP), last]:  # every window is exactly `size` long
        window = page[start : start + size]
        score = len(wanted & set(WORD.findall(window.lower())))
        if score > best_score:
            best_start, best_score = start, score
    return page[best_start : best_start + size]
