"""D6 (A5): takeaways, opportunities, risks and next steps, each linked to the report.

    items = recommendations(report, views, section_results, ctx)   # list[Recommendation]; warnings go to ctx

ONE AI call (prompts.RECOMMENDATIONS_PROMPT) gets the section titles, their text with [n] markers and their sentiment,
and returns 2 to 5 items of each kind. The AI's answer is only a suggestion; these checks in code decide what is kept
("never invent", rule R2):
- section_ids keeps only sections of this report that have content; an item left with none is dropped (so "s99", or
  only empty sections, drops it);
- source_ids keeps only sources cited in those sections; a takeaway, opportunity or risk left with none is dropped
  (a next step may have none);
- the text is put on one line; an empty one, or one over 300 characters, is dropped; near-duplicates (the same words
  after lower-casing and removing punctuation) are dropped; at most MAX_PER_KIND items of each kind are kept;
- when no takeaway is left, the AI is asked once more, told what was wrong (RECOMMENDATIONS_RETRY).
The section texts share TEXT_BUDGET characters in the prompt; a longer section is shortened, with one warning.
A report with only empty sections makes no AI call: no recommendations and one warning. Items are returned grouped by
kind (takeaways, opportunities, risks, next steps), in the AI's order within each kind.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.input import SectionView
from app.agents.analysis.prompts import RECOMMENDATIONS_PROMPT, RECOMMENDATIONS_RETRY
from app.agents.analysis.schema import MAX_RECOMMENDATION_CHARS, Recommendation, SectionSentiment
from app.agents.analysis.sentiment import MAX_SECTION_CHARS, quoted, shorten
from app.chatbot.kb.schema import Report

KINDS = ("takeaway", "opportunity", "risk", "next_step")
_KIND_SET = frozenset(KINDS)
MAX_PER_KIND = 5
TEXT_BUDGET = 16000  # characters of section text in the prompt, shared by the sections (real reports: under 10,000)
MIN_SECTION_CHARS = 1000  # every section keeps at least this much when the budget is shared
SHORTENED_WARNING = "Some long sections were shortened for the recommendations."
NO_CONTENT_WARNING = "No recommendations: the report has no sections with content."
UNUSABLE_WARNING = "No recommendations: the AI answer was not usable."
NO_TAKEAWAY_WARNING = "The AI gave no takeaway linked to the report."
_ID = re.compile(r"\d+")
_WORD = re.compile(r"[a-z0-9]+")

__all__ = ["KINDS", "MAX_PER_KIND", "recommendations"]


class RawRecommendation(BaseModel):
    """One item as the AI wrote it. Loose on purpose: every field is checked in code, item by item."""

    model_config = ConfigDict(extra="ignore")

    kind: Any = ""
    text: Any = ""
    section_ids: Any = Field(default_factory=list)
    source_ids: Any = Field(default_factory=list)


class RawRecommendations(BaseModel):
    model_config = ConfigDict(extra="ignore")

    recommendations: list[RawRecommendation]


def recommendations(
    report: Report,
    views: list[SectionView],
    section_results: list[SectionSentiment] | None,
    ctx: AnalysisContext,
) -> list[Recommendation]:
    """Takeaways, opportunities, risks and next steps linked to the report (see the module docstring)."""
    content = [v for v in views if not v.is_empty]
    if not content:
        ctx.warn(NO_CONTENT_WARNING)
        return []
    prompt = _prompt(report, content, section_results, ctx)
    reply = ctx.ask(prompt, RawRecommendations)
    if reply is None:
        if not ctx.skipping:
            ctx.warn(UNUSABLE_WARNING)
        return []
    items, problems = _check(reply.recommendations, content)
    if not any(item.kind == "takeaway" for item in items):
        note = RECOMMENDATIONS_RETRY.format(problems="; ".join(problems) or "it had no takeaway")
        retry = ctx.ask(prompt + note, RawRecommendations)
        if retry is not None:
            again, problems_again = _check(retry.recommendations, content)
            if any(item.kind == "takeaway" for item in again) or len(again) > len(items):
                items, problems = again, problems_again
        if not any(item.kind == "takeaway" for item in items):
            ctx.warn(NO_TAKEAWAY_WARNING)
    unlinked = sum(1 for p in problems if p.startswith(("points to", "names no source")))
    if unlinked:
        ctx.warn(f"{unlinked} suggested item(s) were left out because they did not point to the report.")
    return items


def _prompt(
    report: Report, content: list[SectionView], results: list[SectionSentiment] | None, ctx: AnalysisContext
) -> str:
    labels = {r.section_id: r.label for r in results or []}
    limit = min(MAX_SECTION_CHARS, max(MIN_SECTION_CHARS, TEXT_BUDGET // len(content)))
    blocks = []
    for v in content:
        text = shorten(v.text, limit)
        if text != v.text:
            ctx.warn(SHORTENED_WARNING)
        label = labels.get(v.section_id, "not judged")
        blocks.append(
            f'Section {v.section_id} "{quoted(v.title)}" (sentiment: {label})\n{quoted(text, keep_lines=True)}'
        )
    return RECOMMENDATIONS_PROMPT.format(topic=quoted(report.topic), sections="\n\n".join(blocks))


def _check(raw: list[RawRecommendation], content: list[SectionView]) -> tuple[list[Recommendation], list[str]]:
    """The items that pass every rule, grouped by kind, and one short problem per dropped item."""
    cited = {v.section_id: v.cited_source_ids for v in content}
    kept: dict[str, list[Recommendation]] = {kind: [] for kind in KINDS}
    seen: set[tuple[str, ...]] = set()
    problems: list[str] = []
    for n, item in enumerate(raw, start=1):
        kind = str(item.kind or "").strip().lower().replace(" ", "_").replace("-", "_")
        text = " ".join(str(item.text or "").split())
        sections = [s for s in dict.fromkeys(_section_ids(item.section_ids, cited)) if s in cited]
        allowed = {source for s in sections for source in cited[s]}
        sources = [i for i in dict.fromkeys(_ints(item.source_ids)) if i in allowed]
        key = tuple(_WORD.findall(text.lower()))
        if kind not in _KIND_SET:
            problems.append(f"item {n} has an unknown kind")
        elif not text:
            problems.append(f"item {n} has no text")
        elif len(text) > MAX_RECOMMENDATION_CHARS:
            problems.append(f"item {n} is longer than {MAX_RECOMMENDATION_CHARS} characters")
        elif not sections:
            problems.append(f"points to no section with content (item {n})")
        elif not sources and kind != "next_step":
            problems.append(f"names no source cited in its sections (item {n})")
        elif key in seen or len(kept[kind]) >= MAX_PER_KIND:
            continue  # a repeat, or more than enough of this kind: dropped quietly
        else:
            seen.add(key)
            kept[kind].append(Recommendation(kind=kind, text=text, section_ids=sections, source_ids=sources))
    return [item for kind in KINDS for item in kept[kind]], problems


def _section_ids(value: Any, known: dict[str, Any]) -> list[str]:
    """Section ids as the report writes them: "s2" as given, and "S2", "2" or "Section s2" when that names a real
    section ("2" -> "s2" only if the report has "s2"). Anything else is kept as written, so the checks drop it."""
    values = value if isinstance(value, list) else [value]
    ids = []
    for v in values:
        if v is None or isinstance(v, bool) or not str(v).strip():
            continue
        text = str(v).strip()
        if text not in known:
            short = re.sub(r"^section\s*", "", text.lower()).strip()
            for candidate in (short, f"s{short}"):
                if candidate in known:
                    text = candidate
                    break
        ids.append(text)
    return ids


def _ints(value: Any) -> list[int]:
    """Source ids as numbers: 3, "3" and "[3]" all give 3; anything else is ignored."""
    values = value if isinstance(value, list) else [value]
    ids = []
    for v in values:
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            ids.append(v)
        elif isinstance(v, str) and (m := _ID.fullmatch(v.strip().strip("[]").strip())):
            ids.append(int(m.group()))
    return ids
