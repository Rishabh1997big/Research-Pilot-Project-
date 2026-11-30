"""D3 (A2), D4 (A3) and D5 (A4): sentiment per section, per source and overall, with rules in code around the AI.

    results = section_sentiments(views, report.topic, warnings=warnings)   # one SectionSentiment per view, in order
    one = section_sentiment(view, report.topic)                            # a single section
    sources = source_sentiment(report, views, section_results=results, warnings=warnings)  # one per report source
    overall = overall_sentiment(results, views, warnings=warnings)                         # section_id "overall"

Rules (in code, whatever the AI says):
- an empty section (one of the fixed texts) is "insufficient", confidence 0, and makes no AI call;
- evidence_source_ids keeps only ids cited in that section (nothing invented);
- a section under MIN_JUDGED_WORDS words is "insufficient" unless the AI calls it "neutral";
- an invalid AI answer is retried once (app.agents.analysis.llm), then the section is "insufficient" with a warning;
  an AI that is down or not set up gives the same result: the analysis goes on (fail soft).
Short sections (up to BATCH_MAX_WORDS words) are judged up to BATCH_SIZE in one call; results keep section order.
Section text is passed inside <<< >>> as quoted data; "<<<" and ">>>" inside the text are neutralised so the text
cannot close the quote and pose as instructions.

Per source (D4): the sentences citing each source (input.sentences_citing) are judged for ALL sources in ONE call,
with the same labels. In code: a source never cited, or cited only in empty or "insufficient" sections, is
"insufficient" and is not sent to the AI; only sources in the report's `sources` list are analysed; section_ids lists
every section citing the source; an invalid answer is retried once, then the sources are "insufficient" with a warning.

Overall (D5): the label is decided in code. Each section's label is weighted by its word count ("insufficient" counts
0); a label holding at least 60% of the weight wins, otherwise "mixed"; no weight at all gives "insufficient" with no AI
call. Then ONE AI call writes only the justification from the per-section results; it cannot change the label. If
that call fails, a sentence built in code is used and a warning added.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal

from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field, field_validator

from app.agents.analysis import prompts
from app.agents.analysis.input import SectionView, sentences_citing
from app.agents.analysis.llm import CallInfo, LLMOutputError, LLMUnavailable, structured_call
from app.agents.analysis.schema import (
    MAX_JUSTIFICATION_CHARS,
    OVERALL_ID,
    VERDICT_LABELS,
    SectionSentiment,
    SourceSentiment,
)
from app.chatbot.kb.schema import Report

logger = logging.getLogger(__name__)

MIN_JUDGED_WORDS = 25
BATCH_SIZE = 6
BATCH_MAX_WORDS = 150  # sections this short or shorter may share one AI call
AI_ERRORS = (LLMUnavailable, LLMOutputError)

EMPTY_REASON = "This section has no content to judge."
FAILED_REASON = "The sentiment of this section could not be judged."
NOT_CITED_REASON = "The report does not cite this source."
ONLY_UNJUDGED_REASON = "Cited only in sections without enough content to judge."
SOURCE_FAILED_REASON = "The use of this source could not be judged."
NOTHING_JUDGED_REASON = "No section of the report has enough content to judge."
WINNING_SHARE = 0.6  # a label holding at least this share of the judged words is the overall label

JudgeLabel = Literal["positive", "neutral", "negative", "mixed"]

__all__ = [
    "MIN_JUDGED_WORDS",
    "overall_sentiment",
    "section_sentiment",
    "section_sentiments",
    "shorten",
    "source_sentiment",
]


def shorten(text: str, limit: int = MAX_JUSTIFICATION_CHARS) -> str:
    """`text` on one line, cut at a word boundary to at most `limit` characters ("..." marks a cut)."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0] or text[: limit - 3]
    return cut.rstrip(" ,;:") + "..."


class SectionJudgement(BaseModel):
    """What the AI answers for one section (the prompt's JSON)."""

    label: JudgeLabel
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str
    evidence_source_ids: list[int] = Field(default_factory=list)

    @field_validator("justification")
    @classmethod
    def _fit(cls, value: str) -> str:
        return shorten(value)


class BatchItem(SectionJudgement):
    section_id: str


class BatchJudgement(BaseModel):
    """What the AI answers for several sections at once."""

    sections: list[BatchItem]


class SourceJudgement(BaseModel):
    """What the AI answers for one source."""

    source_id: int
    label: JudgeLabel
    justification: str

    @field_validator("justification")
    @classmethod
    def _fit(cls, value: str) -> str:
        return shorten(value)


class SourcesJudgement(BaseModel):
    """What the AI answers for all sources of a report."""

    sources: list[SourceJudgement]


class OverallJustification(BaseModel):
    """What the AI answers for the overall sentiment: the justification only (any label it adds is ignored)."""

    justification: str

    @field_validator("justification")
    @classmethod
    def _fit(cls, value: str) -> str:
        value = shorten(value)
        if not value:
            raise ValueError("the justification is empty")
        return value


def section_sentiment(
    view: SectionView,
    topic: str,
    llm: Runnable | None = None,
    *,
    warnings: list[str] | None = None,
    info: CallInfo | None = None,
) -> SectionSentiment:
    """The sentiment of one section. `llm` defaults to the team layer's model; warnings are appended to `warnings`."""
    if view.is_empty:
        return insufficient(view.section_id, EMPTY_REASON)
    prompt = prompts.SECTION_SENTIMENT_PROMPT.format(
        topic=quote(topic), title=quote(view.title), text_with_markers=quote(view.text)
    )
    try:
        judgement = structured_call(prompt, SectionJudgement, llm=llm, info=info)
    except AI_ERRORS as exc:
        _warn(warnings, f"Section {view.section_id}: sentiment not judged ({exc.message}); marked insufficient.")
        return insufficient(view.section_id, FAILED_REASON)
    return apply_rules(view, judgement, warnings)


def section_sentiments(
    views: Sequence[SectionView],
    topic: str,
    llm: Runnable | None = None,
    *,
    warnings: list[str] | None = None,
    info: CallInfo | None = None,
) -> list[SectionSentiment]:
    """One SectionSentiment per view, in the same order. Short sections are judged up to BATCH_SIZE per call."""
    results: dict[str, SectionSentiment] = {}
    for view in views:
        if view.is_empty:
            results[view.section_id] = insufficient(view.section_id, EMPTY_REASON)
    short = [v for v in views if not v.is_empty and v.word_count <= BATCH_MAX_WORDS]
    for start in range(0, len(short), BATCH_SIZE):
        group = short[start : start + BATCH_SIZE]
        if len(group) == 1:
            results[group[0].section_id] = section_sentiment(group[0], topic, llm, warnings=warnings, info=info)
        else:
            results.update(_judge_batch(group, topic, llm, warnings, info))
    for view in views:
        if view.section_id not in results:
            results[view.section_id] = section_sentiment(view, topic, llm, warnings=warnings, info=info)
    return [results[view.section_id] for view in views]


def source_sentiment(
    report: Report,
    views: Sequence[SectionView],
    llm: Runnable | None = None,
    *,
    section_results: Sequence[SectionSentiment] | None = None,
    warnings: list[str] | None = None,
    info: CallInfo | None = None,
) -> list[SourceSentiment]:
    """One SourceSentiment per source in the report's `sources` list (by source id), from at most ONE AI call.

    `section_results` (from section_sentiments) tells which sections are "insufficient"; without it only empty
    sections count as unjudged."""
    unjudged = {v.section_id for v in views if v.is_empty}
    unjudged |= {r.section_id for r in section_results or () if r.label == "insufficient"}
    sentences = sentences_citing(report)
    results: dict[int, SourceSentiment] = {}
    cited_in: dict[int, list[str]] = {}
    to_judge = []
    for source in sorted(report.sources, key=lambda s: s.id):
        section_ids = [v.section_id for v in views if source.id in v.cited_source_ids]
        cited_in[source.id] = section_ids
        if not section_ids:
            results[source.id] = _insufficient_source(source.id, NOT_CITED_REASON, section_ids)
        elif all(sid in unjudged for sid in section_ids):
            results[source.id] = _insufficient_source(source.id, ONLY_UNJUDGED_REASON, section_ids)
        else:
            to_judge.append(source)
    if to_judge:
        results.update(_judge_sources(report, to_judge, sentences, cited_in, llm, warnings, info))
    return [results[source_id] for source_id in sorted(results)]


def overall_sentiment(
    section_results: Sequence[SectionSentiment],
    views: Sequence[SectionView],
    llm: Runnable | None = None,
    *,
    warnings: list[str] | None = None,
    info: CallInfo | None = None,
) -> SectionSentiment:
    """The overall sentiment (section_id "overall"): label decided in code, justification from at most ONE AI call."""
    view_by_id = {v.section_id: v for v in views}
    judged = [r for r in section_results if r.label != "insufficient" and _weight(r, view_by_id) > 0]
    total = sum(_weight(r, view_by_id) for r in judged)
    if total == 0:
        return insufficient(OVERALL_ID, NOTHING_JUDGED_REASON)
    weights: dict[str, int] = {}
    for result in judged:
        weights[result.label] = weights.get(result.label, 0) + _weight(result, view_by_id)
    top_label = max(weights, key=lambda label: weights[label])  # on a tie: the label met first, in section order
    top_share = weights[top_label] / total
    if weights[top_label] * 10 >= total * round(WINNING_SHARE * 10):  # integer maths: exactly 60% wins
        label, confidence = top_label, top_share
        backing = [r for r in judged if r.label == top_label]
    else:
        label, confidence = "mixed", 1 - top_share  # the more evenly split, the more clearly mixed
        backing = judged
    evidence = list(dict.fromkeys(n for r in backing for n in r.evidence_source_ids))
    fallback = _overall_sentence(label, judged, weights, total, len(section_results))
    justification = _overall_justification(label, judged, view_by_id, total, fallback, llm, warnings, info)
    return SectionSentiment(
        section_id=OVERALL_ID,
        label=label,
        confidence=round(confidence, 2),
        justification=justification,
        evidence_source_ids=evidence,
    )


def apply_rules(view: SectionView, judgement: SectionJudgement, warnings: list[str] | None) -> SectionSentiment:
    """The code rules on top of the AI's judgement: short sections, evidence only from this section."""
    if view.word_count < MIN_JUDGED_WORDS and judgement.label != "neutral":
        return insufficient(view.section_id, f"Too short to judge ({view.word_count} words).")
    cited = view.cited_source_ids
    evidence = [n for n in dict.fromkeys(judgement.evidence_source_ids) if n in cited]
    if judgement.label in VERDICT_LABELS and not evidence:
        if not cited:
            _warn(warnings, f"Section {view.section_id}: a {judgement.label} judgement cites no source; insufficient.")
            return insufficient(view.section_id, "No cited source supports a judgement.")
        evidence = list(cited)
        _warn(warnings, f"Section {view.section_id}: the AI named no cited source; all sources of the section used.")
    return SectionSentiment(
        section_id=view.section_id,
        label=judgement.label,
        confidence=judgement.confidence,
        justification=judgement.justification,
        evidence_source_ids=evidence,
    )


def insufficient(section_id: str, reason: str) -> SectionSentiment:
    return SectionSentiment(section_id=section_id, label="insufficient", confidence=0.0, justification=shorten(reason))


def quote(text: str) -> str:
    """Report text made safe to put inside <<< >>>: it cannot close the quote."""
    return str(text).replace("<<<", "‹‹‹").replace(">>>", "›››")


def _judge_batch(
    group: list[SectionView],
    topic: str,
    llm: Runnable | None,
    warnings: list[str] | None,
    info: CallInfo | None,
) -> dict[str, SectionSentiment]:
    items = "\n".join(
        prompts.SECTION_BATCH_ITEM.format(
            section_id=quote(v.section_id), title=quote(v.title), text_with_markers=quote(v.text)
        )
        for v in group
    )
    prompt = prompts.SECTION_SENTIMENT_BATCH_PROMPT.format(topic=quote(topic), sections=items)
    ids = ", ".join(v.section_id for v in group)
    try:
        batch = structured_call(prompt, BatchJudgement, llm=llm, info=info)
    except AI_ERRORS as exc:
        _warn(warnings, f"Sections {ids}: sentiment not judged ({exc.message}); marked insufficient.")
        return {v.section_id: insufficient(v.section_id, FAILED_REASON) for v in group}
    answers: dict[str, BatchItem] = {}
    for item in batch.sections:
        answers.setdefault(item.section_id, item)  # the first answer for a section counts; unknown ids are ignored
    results = {}
    for view in group:
        item = answers.get(view.section_id)
        if item is None:
            _warn(warnings, f"Section {view.section_id}: missing from the AI's answer; marked insufficient.")
            results[view.section_id] = insufficient(view.section_id, FAILED_REASON)
        else:
            results[view.section_id] = apply_rules(view, item, warnings)
    return results


def _weight(result: SectionSentiment, view_by_id: dict[str, SectionView]) -> int:
    view = view_by_id.get(result.section_id)
    return 0 if view is None else view.word_count  # callers pass judged sections only ("insufficient" counts 0)


def _overall_justification(
    label: str,
    judged: list[SectionSentiment],
    view_by_id: dict[str, SectionView],
    total: int,
    fallback: str,
    llm: Runnable | None,
    warnings: list[str] | None,
    info: CallInfo | None,
) -> str:
    items = "\n".join(
        prompts.OVERALL_ITEM.format(
            section_id=quote(r.section_id),
            title=quote(view_by_id[r.section_id].title),
            label=r.label,
            share=round(100 * _weight(r, view_by_id) / total),
            justification=quote(r.justification),
        )
        for r in judged
    )
    prompt = prompts.OVERALL_JUSTIFICATION_PROMPT.format(label=label, sections=items)
    try:
        return structured_call(prompt, OverallJustification, llm=llm, info=info).justification
    except AI_ERRORS as exc:
        _warn(warnings, f"Overall sentiment: justification not written ({exc.message}); a plain summary is used.")
        return fallback


def _overall_sentence(label: str, judged: list[SectionSentiment], weights: dict[str, int], total: int, n: int) -> str:
    """A plain justification built in code, e.g. "3 of 4 sections are positive." """
    counts: dict[str, int] = {}
    for result in judged:
        counts[result.label] = counts.get(result.label, 0) + 1
    if label == "mixed" and counts.get("mixed", 0) != len(judged):
        parts = ", ".join(f"{counts[lab]} {lab}" for lab in sorted(counts, key=lambda lab: -weights[lab]))
        sentence = f"The sections disagree: {parts}."
    else:
        verb = "is" if counts[label] == 1 else "are"
        sentence = f"{counts[label]} of {n} sections {verb} {label}."
        if counts[label] * 2 <= len(judged):  # won by length, not by number: say so
            holds = "It holds" if counts[label] == 1 else "They hold"
            sentence += f" {holds} {round(100 * weights[label] / total)}% of the judged text."
    if len(judged) < n:
        sentence += f" {n - len(judged)} could not be judged."
    return shorten(sentence)


def _judge_sources(
    report: Report,
    to_judge: list,
    sentences: dict[int, list[tuple[str, str]]],
    cited_in: dict[int, list[str]],
    llm: Runnable | None,
    warnings: list[str] | None,
    info: CallInfo | None,
) -> dict[int, SourceSentiment]:
    blocks = []
    for source in to_judge:
        lines = [prompts.SOURCE_ITEM.format(source_id=source.id, title=quote(source.title or source.url))]
        lines += [
            prompts.SOURCE_SENTENCE.format(section_id=quote(section_id), sentence=quote(sentence))
            for section_id, sentence in sentences.get(source.id, [])
        ]
        blocks.append("\n".join(lines))
    prompt = prompts.SOURCE_SENTIMENT_PROMPT.format(
        topic=quote(report.topic or report.title), sources="\n".join(blocks)
    )
    ids = ", ".join(str(source.id) for source in to_judge)
    try:
        batch = structured_call(prompt, SourcesJudgement, llm=llm, info=info)
    except AI_ERRORS as exc:
        _warn(warnings, f"Sources {ids}: sentiment not judged ({exc.message}); marked insufficient.")
        return {s.id: _insufficient_source(s.id, SOURCE_FAILED_REASON, cited_in[s.id]) for s in to_judge}
    answers: dict[int, SourceJudgement] = {}
    for item in batch.sources:
        answers.setdefault(item.source_id, item)  # the first answer counts; ids not asked about are ignored
    results = {}
    for source in to_judge:
        item = answers.get(source.id)
        if item is None:
            _warn(warnings, f"Source {source.id}: missing from the AI's answer; marked insufficient.")
            results[source.id] = _insufficient_source(source.id, SOURCE_FAILED_REASON, cited_in[source.id])
        else:
            results[source.id] = SourceSentiment(
                source_id=source.id,
                label=item.label,
                justification=item.justification,
                section_ids=cited_in[source.id],
            )
    return results


def _insufficient_source(source_id: int, reason: str, section_ids: list[str]) -> SourceSentiment:
    return SourceSentiment(
        source_id=source_id, label="insufficient", justification=shorten(reason), section_ids=section_ids
    )


def _warn(warnings: list[str] | None, message: str) -> None:
    logger.info("Analysis: %s", message)
    if warnings is not None:
        warnings.append(message)
