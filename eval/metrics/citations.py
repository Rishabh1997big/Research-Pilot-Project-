"""E3 (B2): citation validity. For every citation: the link works AND the cited page really supports the sentence.

    result = citation_validity(report, judge, pages=PageTexts(), check=link_checker())
    result["score"]              # passes / all citations
    result["score_checkable"]    # passes / citations that could be checked (no blocked link, page text, judged)
    result["citations"]          # one row per citation: sentence, source, link status, page origin, verdict, reason

A citation is one (sentence, source) pair: a sentence citing [2, 5] gives two. It PASSES when its link answers ("ok")
and the judge says the page supports the sentence ("yes"; "partial" does not pass). Counted apart, never as a
failure of the report: a link the site refuses to robots ("blocked"), a page with no text to judge ("no page") and a
judge answer that could not be used ("unjudged"). The judge sees each cited page ONCE with all the sentences citing
it (one AI call per cited page, cached). A long page is not simply cut: the judge gets the parts of it that best match
the sentences being judged (relevant_parts), at most MAX_PAGE_CHARS in page order, so evidence deep in a long page
(a 100,000-character Wikipedia article) is still seen. Links are checked once per run with the app's own checker
(app/tools/urlcheck.check_url: private addresses refused) and cached in eval/cache/urls.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.tools.cache import DiskCache
from eval.config import URL_CACHE
from eval.judge import Judge
from eval.metrics.report_metrics import cited_numbers, plain_text, sentences
from eval.pages import PageTexts
from eval.prompts import CITATION_PROMPT, CITATION_VERSION

MAX_PAGE_CHARS = 12000
PART_CHARS = 1500  # a long page is split into parts of about this size, the best-matching ones are kept
_TOKEN = re.compile(r"[a-z0-9]+(?:[.,%][0-9]+)?%?")
_STOP = frozenset(
    "the and for with that this from are was were has have its into over than which their about while".split()
)
MAX_SENTENCES_PER_CALL = 25
URL_CACHE_HOURS = 24 * 7

LinkCheck = Callable[[str], str]  # url -> "ok" | "broken" | "blocked" | "timeout"

__all__ = ["citation_validity", "citations_of", "link_checker", "relevant_parts"]


class SupportItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    n: int
    verdict: Literal["yes", "partial", "no"]
    reason: str = ""


class SupportVerdicts(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdicts: list[SupportItem] = Field(default_factory=list)


def citations_of(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Every (section, sentence, source) citation of a report, in reading order; markers with no source are skipped
    (the report contract forbids them; measure_report counts them as invalid_citations)."""
    known = {int(s["id"]) for s in report.get("sources", [])}
    rows = []
    for section in report.get("sections", []):
        for sentence in sentences(section.get("text", "")):
            for source_id in dict.fromkeys(cited_numbers(sentence)):
                if source_id in known:
                    rows.append(
                        {"section_id": section.get("section_id", ""), "sentence": plain_text(sentence),
                         "source_id": source_id}
                    )  # fmt: skip
    return rows


def link_checker(cache_dir=URL_CACHE) -> LinkCheck:
    """The app's link check, each URL checked once and remembered for a week."""
    from app.agents.research.config import ResearchConfig
    from app.tools.urlcheck import check_url

    config = ResearchConfig.from_env()
    cache = DiskCache(cache_dir, ttl_hours=URL_CACHE_HOURS, mode="readwrite")

    def check(url: str) -> str:
        saved = cache.get(url)
        if isinstance(saved, str):
            return saved
        status = check_url(url, config)
        cache.put(url, status)
        return status

    return check


def citation_validity(report: dict[str, Any], judge: Judge, pages: PageTexts, check: LinkCheck) -> dict[str, Any]:
    sources = {int(s["id"]): s for s in report.get("sources", [])}
    rows = citations_of(report)
    by_source: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_source[row["source_id"]].append(row)
    links: dict[str, str] = {}
    for source_id, cited in by_source.items():
        url = str(sources[source_id].get("url", ""))
        if url not in links:
            try:
                links[url] = check(url) if url.lower().startswith(("http://", "https://")) else "broken"
            except Exception:  # a checker failure is a link we could not confirm, never a crash
                links[url] = "timeout"
        text, origin = pages.text(url)
        for row in cited:
            row.update(url=url, link=links[url], page_origin=origin, verdict=None, reason="")
        if not text:
            for row in cited:
                row["status"] = "no page"
            continue
        _judge_page(judge, sources[source_id], text, cited)
    for row in rows:
        row.setdefault("status", _status(row))
    return _score(rows)


def _judge_page(judge: Judge, source: dict[str, Any], text: str, cited: list[dict[str, Any]]) -> None:
    page = relevant_parts(text, [row["sentence"] for row in cited])
    title = " ".join(str(source.get("title", "")).split()).replace('"', "'")
    for start in range(0, len(cited), MAX_SENTENCES_PER_CALL):
        chunk = cited[start : start + MAX_SENTENCES_PER_CALL]
        listing = "\n".join(f"{n}. {row['sentence']}" for n, row in enumerate(chunk, start=1))
        prompt = CITATION_PROMPT.format(title=title, page=_fence(page), sentences=_fence(listing))
        verdict = judge.ask("citation", CITATION_VERSION, prompt, SupportVerdicts)
        answers = {item.n: item for item in verdict.value.verdicts} if verdict.value else {}
        for n, row in enumerate(chunk, start=1):
            item = answers.get(n)
            if item is None:
                row["status"] = "unjudged"
                row["reason"] = verdict.error or "the judge left this sentence out"
            else:
                row["verdict"], row["reason"] = item.verdict, item.reason[:200]


def relevant_parts(text: str, sentences: list[str], limit: int = MAX_PAGE_CHARS) -> str:
    """The page as it is when short enough; otherwise its opening part plus the parts sharing the most words with the
    sentences (numbers count three times), up to `limit` characters, in page order, joined by " [...] ".
    Deterministic, no AI."""
    if len(text) <= limit:
        return text
    wanted = {t for s in sentences for t in _TOKEN.findall(s.lower()) if t not in _STOP and len(t) > 2}
    parts = [text[i : i + PART_CHARS] for i in range(0, len(text), PART_CHARS)]

    def score(n: int) -> int:
        found = set(_TOKEN.findall(parts[n].lower())) & wanted
        return sum(3 if any(c.isdigit() for c in t) else 1 for t in found)

    budget = max(1, limit // PART_CHARS)
    best = sorted(range(1, len(parts)), key=lambda n: (-score(n), n))[: budget - 1]
    return " [...] ".join(parts[n] for n in sorted([0, *best]))


def _status(row: dict[str, Any]) -> str:
    if row["link"] == "blocked":
        return "blocked"
    return "pass" if row["link"] == "ok" and row["verdict"] == "yes" else "fail"


def _score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = defaultdict(int)
    for row in rows:
        count[row["status"]] += 1
    total = len(rows)
    checkable = count["pass"] + count["fail"]
    verdicts = [row["verdict"] for row in rows if row["verdict"]]
    return {
        "score": round(count["pass"] / total, 4) if total else None,
        "score_checkable": round(count["pass"] / checkable, 4) if checkable else None,
        "citations": total,
        "passed": count["pass"],
        "failed": count["fail"],
        "blocked": count["blocked"],
        "no_page": count["no page"],
        "unjudged": count["unjudged"],
        "links_ok": sum(1 for row in rows if row.get("link") == "ok"),
        "supported_yes": verdicts.count("yes"),
        "supported_partial": verdicts.count("partial"),
        "supported_no": verdicts.count("no"),
        "rows": rows,
    }


def _fence(text: str) -> str:
    return text.replace("<<<", "<< <").replace(">>>", "> >>")
