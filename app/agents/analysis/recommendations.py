"""D6 (A5): takeaways, opportunities, risks and next steps, each linked to the report sections and sources behind it.

    items, warnings = recommendations(report, views, section_results)

ONE AI call gets the section titles, their texts (with [n] markers) and the per-section sentiment. Then the code checks
every item on its own (the "never invent" rule, R2), so one bad item never costs the others:
- dropped: no section_ids, any section id not in the report, or only empty sections;
- source_ids: only ids cited in the item's sections are kept (made-up ids are removed); an item other than a next_step
  left with no source is dropped;
- text: [n] markers removed (source_ids carry the links) and spaces trimmed; over 300 characters dropped;
  near-duplicates (same words after lower-casing and removing punctuation) dropped; at most MAX_PER_KIND per kind;
- no takeaway left: ONE retry that tells the AI what was wrong.
A report with only empty sections makes no AI call and gives no recommendations and one warning. If the AI fails, the
result is no recommendations and a warning (fail soft).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.agents.analysis import prompts
from app.agents.analysis.input import SectionView, plain_text
from app.agents.analysis.llm import CallInfo, structured_call
from app.agents.analysis.schema import MAX_RECOMMENDATION_CHARS, Recommendation, SectionSentiment
from app.agents.analysis.sentiment import AI_ERRORS, quote, quote_inline, report_topic
from app.chatbot.kb.schema import Report

KINDS = ("takeaway", "opportunity", "risk", "next_step")
MAX_PER_KIND = 5
_KIND_ALIASES = {"takeaways": "takeaway", "opportunities": "opportunity", "risks": "risk", "next_steps": "next_step"}
_PUNCTUATION = re.compile(r"[^\w\s]")

ALL_EMPTY_WARNING = "Recommendations: every section of the report is empty, so there is nothing to recommend from."

__all__ = ["KINDS", "MAX_PER_KIND", "recommendations"]


class RecommendationsAnswer(BaseModel):
    """What the AI answers. Items are checked one by one in code (see check_items)."""

    recommendations: list[Any]


def recommendations(
    report: Report,
    views: Sequence[SectionView],
    section_results: Sequence[SectionSentiment] | None = None,
    llm: Runnable | None = None,
    *,
    info: CallInfo | None = None,
) -> tuple[list[Recommendation], list[str]]:
    """The checked recommendations (grouped by kind, in KINDS order) and the warnings."""
    warnings: list[str] = []
    if not any(not v.is_empty for v in views):
        return [], [ALL_EMPTY_WARNING]
    prompt = build_prompt(report, views, section_results)
    first = _ask(prompt, views, llm, info, warnings)
    if first is None:
        return [], warnings
    items, problems = first
    if not any(item.kind == "takeaway" for item in items):
        problems = problems or ["no takeaway was given"]
        retry = _ask(
            prompt + prompts.RECOMMENDATIONS_RETRY.format(problems="; ".join(problems)), views, llm, info, warnings
        )
        if retry is not None and any(item.kind == "takeaway" for item in retry[0]):
            items, problems = retry
        else:
            warnings.append("Recommendations: no usable takeaway, even after asking again.")
    dropped = len(problems)
    if dropped:
        warnings.append(f"Recommendations: {dropped} item(s) dropped because they were not linked to the report.")
    return items, warnings


def build_prompt(
    report: Report, views: Sequence[SectionView], section_results: Sequence[SectionSentiment] | None
) -> str:
    labels = {r.section_id: r.label for r in section_results or ()}
    sections = "\n".join(
        prompts.RECOMMENDATION_SECTION.format(
            section_id=quote_inline(v.section_id),
            title=quote_inline(v.title),
            label=labels.get(v.section_id, "not judged"),
            text_with_markers=quote(v.text),
        )
        for v in views
        if not v.is_empty
    )
    return prompts.RECOMMENDATIONS_PROMPT.format(topic=quote_inline(report_topic(report)), sections=sections)


def check_items(raw_items: Sequence[Any], views: Sequence[SectionView]) -> tuple[list[Recommendation], list[str]]:
    """The items that pass every rule, grouped by kind, and one problem line per dropped item (duplicates and items
    over the per-kind limit are dropped silently: they are not mistakes)."""
    by_id = {v.section_id: v for v in views}
    kept: dict[str, list[Recommendation]] = {kind: [] for kind in KINDS}
    seen: set[str] = set()
    problems: list[str] = []
    for number, raw in enumerate(raw_items, 1):
        try:
            item = _check_item(raw, by_id)
        except ValueError as exc:
            problems.append(f"item {number}: {exc}")
            continue
        key = " ".join(_PUNCTUATION.sub(" ", item.text.lower()).split())
        if key in seen or len(kept[item.kind]) >= MAX_PER_KIND:
            continue
        seen.add(key)
        kept[item.kind].append(item)
    return [item for kind in KINDS for item in kept[kind]], problems


def _check_item(raw: Any, by_id: dict[str, SectionView]) -> Recommendation:
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    kind = str(raw.get("kind", "")).strip().lower().replace(" ", "_").replace("-", "_")
    kind = _KIND_ALIASES.get(kind, kind)
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}")
    text = " ".join(plain_text(str(raw.get("text") or "")).split())  # [n] markers removed: source_ids carry them
    if not text:
        raise ValueError("no text")
    if len(text) > MAX_RECOMMENDATION_CHARS:
        raise ValueError(f"text over {MAX_RECOMMENDATION_CHARS} characters")
    section_ids = list(dict.fromkeys(str(s).strip() for s in _as_list(raw.get("section_ids"))))
    if not section_ids:
        raise ValueError("no section_ids")
    unknown = [s for s in section_ids if s not in by_id]
    if unknown:
        raise ValueError(f"section {', '.join(unknown)} is not in the report")
    section_ids = [s for s in section_ids if not by_id[s].is_empty]
    if not section_ids:
        raise ValueError("it points only to empty sections")
    cited = {n for s in section_ids for n in by_id[s].cited_source_ids}
    source_ids = [n for n in dict.fromkeys(_ints(raw.get("source_ids"))) if n in cited]
    if not source_ids and kind != "next_step":
        raise ValueError("no source cited in its sections")
    return Recommendation(kind=kind, text=text, section_ids=section_ids, source_ids=source_ids)


def _ask(
    prompt: str, views: Sequence[SectionView], llm: Runnable | None, info: CallInfo | None, warnings: list[str]
) -> tuple[list[Recommendation], list[str]] | None:
    try:
        answer = structured_call(prompt, RecommendationsAnswer, llm=llm, info=info)
    except AI_ERRORS as exc:
        warnings.append(f"Recommendations: not written ({exc.message}).")
        return None
    return check_items(answer.recommendations, views)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, list | tuple) else [value]


def _ints(value: Any) -> list[int]:
    numbers = []
    for item in _as_list(value):
        try:
            numbers.append(int(item))
        except (TypeError, ValueError):
            continue
    return numbers
