"""D3 (A2): sentiment per section, judged by the AI with rules in code around it.

    results = section_sentiments(views, report.topic, warnings=warnings)   # one SectionSentiment per view, in order
    one = section_sentiment(view, report.topic)                            # a single section

Rules (in code, whatever the AI says):
- an empty section (one of the fixed texts) is "insufficient", confidence 0, and makes no AI call;
- evidence_source_ids keeps only ids cited in that section (nothing invented);
- a section under MIN_JUDGED_WORDS words is "insufficient" unless the AI calls it "neutral";
- an invalid AI answer is retried once (app.agents.analysis.llm), then the section is "insufficient" with a warning;
  an AI that is down or not set up gives the same result: the analysis goes on (fail soft).
Short sections (up to BATCH_MAX_WORDS words) are judged up to BATCH_SIZE in one call; results keep section order.
Section text is passed inside <<< >>> as quoted data; "<<<" and ">>>" inside the text are neutralised so the text
cannot close the quote and pose as instructions.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal

from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field, field_validator

from app.agents.analysis import prompts
from app.agents.analysis.input import SectionView
from app.agents.analysis.llm import CallInfo, LLMOutputError, LLMUnavailable, structured_call
from app.agents.analysis.schema import MAX_JUSTIFICATION_CHARS, VERDICT_LABELS, SectionSentiment

logger = logging.getLogger(__name__)

MIN_JUDGED_WORDS = 25
BATCH_SIZE = 6
BATCH_MAX_WORDS = 150  # sections this short or shorter may share one AI call
AI_ERRORS = (LLMUnavailable, LLMOutputError)

EMPTY_REASON = "This section has no content to judge."
FAILED_REASON = "The sentiment of this section could not be judged."

JudgeLabel = Literal["positive", "neutral", "negative", "mixed"]

__all__ = ["MIN_JUDGED_WORDS", "section_sentiment", "section_sentiments", "shorten"]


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


def _warn(warnings: list[str] | None, message: str) -> None:
    logger.info("Analysis: %s", message)
    if warnings is not None:
        warnings.append(message)
