"""E4 (B2, part 2): hallucination rate: how many of a report's claims are not supported by the pages they cite?

    pages = page_finder(research_cache_dir=RESEARCH_CACHE_DIR)     # E3's page loading
    result = hallucination_rate(report, pages, judge)              # judge: eval.judge.Judge
    result.rate, result.counts, result.unsupported

- A claim is a sentence with at least one [n]. A sentence without one is counted apart as "uncited" (the report
  rules say every claim must be cited, so this should be 0). Empty sections (the fixed texts in
  app/agents/research/prompts.py: no information, failed, skipped) have no claims and no uncited sentences.
- The judge reads the claim and the text of ALL the pages it cites together and answers supported, partly or
  unsupported. A claim citing ONE source is asked E3's question with E3's prompt (citation-support), the same
  sentence and the same page excerpt, so the answer E3 already cached is reused with no new AI call (yes, partial
  and no map to supported, partly and unsupported). A claim citing several sources uses claim-grounding.
- Status of each claim: supported, partly, unsupported; no_page (none of its sources has page text: not judged,
  counted apart); error (the judge gave no valid answer: null with the reason).

rate = unsupported / (claims - error - no_page)    (partly is reported apart and is NOT counted as unsupported)
None when no claim could be judged. JudgeLimitReached is not caught: the run saves and stops.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.research.prompts import FIXED_TEXTS
from eval.judge import Judge
from eval.metrics.citations import PAGE_MAX_CHARS, PageFinder, PageText, SupportAnswer, excerpt
from eval.metrics.report_metrics import cited_numbers, plain_text, sentences
from eval.prompts import CITATION_SUPPORT, CLAIM_GROUNDING

MIN_EXCERPT_CHARS = 2000  # with several pages, each gets PAGE_MAX_CHARS / n characters, but never fewer than this
FROM_E3 = {"yes": "supported", "partial": "partly", "no": "unsupported"}

Verdict = Literal["supported", "partly", "unsupported"]
Status = Literal["supported", "partly", "unsupported", "no_page", "error"]


class GroundingAnswer(BaseModel):
    verdict: Verdict
    reason: str = Field(min_length=1, max_length=300)


class Claim(BaseModel):
    section_id: str
    claim: str  # without citation markers
    source_ids: list[int]
    pages_used: list[int]  # sources whose page text the judge saw
    pages_missing: list[int]  # cited sources with no page text (or not in the report)
    prompt_version: str | None  # which prompt judged it (None: not judged)
    verdict: Verdict | None = None
    status: Status
    reason: str = ""


class Grounding(BaseModel):
    rate: float | None
    counts: dict[str, int]  # claims, supported, partly, unsupported, no_page, error, uncited, sentences
    unsupported: list[Claim]
    claims: list[Claim]
    uncited: list[dict[str, str]]  # {"section_id", "sentence"} for sentences without a citation
    judge_model: str
    prompt_versions: dict[str, str]
    errors: list[str] = Field(default_factory=list)


def is_empty_section(section: dict[str, Any]) -> bool:
    text = " ".join(section.get("text", "").split())
    return not text or text in FIXED_TEXTS


def hallucination_rate(report: dict[str, Any], pages: PageFinder, judge: Judge) -> Grounding:
    urls = {int(s["id"]): s.get("url") for s in report.get("sources", [])}
    page_memo: dict[str, PageText | None] = {}
    claims: list[Claim] = []
    uncited: list[dict[str, str]] = []
    sentence_count = 0
    for section in report.get("sections", []):
        if is_empty_section(section):
            continue
        for raw in sentences(section.get("text", "")):
            sentence_count += 1
            source_ids = list(dict.fromkeys(cited_numbers(raw)))
            if not source_ids:
                uncited.append({"section_id": section["section_id"], "sentence": plain_text(raw)})
                continue
            claims.append(_judge_claim(section["section_id"], plain_text(raw), source_ids, urls, pages, page_memo,
                                       judge))  # fmt: skip

    counts = Counter(c.status for c in claims)
    judged = len(claims) - counts["error"] - counts["no_page"]
    keys = ("supported", "partly", "unsupported", "no_page", "error")
    return Grounding(
        rate=round(counts["unsupported"] / judged, 4) if judged else None,
        counts={"claims": len(claims), **{k: counts.get(k, 0) for k in keys}, "uncited": len(uncited),
                "sentences": sentence_count},  # fmt: skip
        unsupported=[c for c in claims if c.status == "unsupported"],
        claims=claims,
        uncited=uncited,
        judge_model=judge.model_name,
        prompt_versions={p.kind: p.version for p in (CITATION_SUPPORT, CLAIM_GROUNDING)},
        errors=[f"{c.section_id}: {c.reason}" for c in claims if c.status == "error"],
    )


def _judge_claim(
    section_id: str,
    claim: str,
    source_ids: list[int],
    urls: dict[int, str | None],
    pages: PageFinder,
    page_memo: dict[str, PageText | None],
    judge: Judge,
) -> Claim:
    texts: dict[int, str] = {}
    for source_id in source_ids:
        url = urls.get(source_id)
        if not url:
            continue
        if url not in page_memo:
            page_memo[url] = pages(url)
        if page_memo[url] is not None:
            texts[source_id] = page_memo[url].text
    base = {
        "section_id": section_id, "claim": claim, "source_ids": source_ids,
        "pages_used": list(texts), "pages_missing": [s for s in source_ids if s not in texts],
    }  # fmt: skip
    if not texts:
        return Claim(**base, prompt_version=None, status="no_page", reason="no page text for any cited source")

    if len(source_ids) == 1:  # E3's question exactly: E3's cached answer is reused
        prompt = CITATION_SUPPORT.render(sentence=claim, page=excerpt(texts[source_ids[0]], claim))
        answer = judge.ask(CITATION_SUPPORT.kind, CITATION_SUPPORT.version, prompt, SupportAnswer)
        version = CITATION_SUPPORT.version
        verdict = FROM_E3[answer.verdict] if answer is not None else None
    else:
        size = max(MIN_EXCERPT_CHARS, PAGE_MAX_CHARS // len(texts))
        joined = "\n\n".join(f"[{sid}]\n{excerpt(text, claim, size)}" for sid, text in texts.items())
        prompt = CLAIM_GROUNDING.render(claim=claim, pages=joined)
        answer = judge.ask(CLAIM_GROUNDING.kind, CLAIM_GROUNDING.version, prompt, GroundingAnswer)
        version = CLAIM_GROUNDING.version
        verdict = answer.verdict if answer is not None else None

    if answer is None:
        return Claim(**base, prompt_version=version, status="error", reason=judge.last_error or "no valid judge answer")
    reason = answer.reason
    if base["pages_missing"]:
        reason += f" (no page text for [{', '.join(map(str, base['pages_missing']))}])"
    return Claim(**base, prompt_version=version, verdict=verdict, status=verdict, reason=reason)
