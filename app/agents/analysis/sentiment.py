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
A positive, negative or mixed answer must name evidence cited in the section; an answer without it is invalid and
retried, never filled in by code. Labels are read case-insensitively ("Positive" is "positive").
In a batch, every entry is checked on its own: good entries are kept, and only the entries that are invalid or missing
are asked again, once, in one call; what still fails is "insufficient" with a warning.
Section text is passed inside <<< >>> as quoted data; "<<<" and ">>>" inside the text are neutralised so the text
cannot close the quote and pose as instructions. Titles and the topic sit inside "..." in the prompt, so their double
quotes and line breaks are neutralised too. A blank topic is shown as NO_TOPIC; callers pass report_topic(report).

Per source (D4): the sentences citing each source (input.sentences_citing) are judged for ALL sources in ONE call,
with the same labels. In code: a source never cited, or cited only in empty or "insufficient" sections, is
"insufficient" and is not sent to the AI; only sources in the report's `sources` list are analysed; section_ids lists
every section citing the source; entries are checked one by one as for sections (only invalid or missing ones are
asked again, once). A source whose sections could not be judged (the AI failed) says so, not "not enough content".

Overall (D5): the label is decided in code. Each section's label is weighted by its word count ("insufficient" counts
0); a label holding at least 60% of the weight wins, otherwise "mixed"; no weight at all gives "insufficient" with no AI
call. Then ONE AI call writes only the justification from the per-section results; it cannot change the label. If
that call fails, a sentence built in code is used and a warning added.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any, Literal

from langchain_core.runnables import Runnable
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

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
SECTIONS_FAILED_REASON = "Could not be judged: the sections citing it could not be judged."
OVERALL_FAILED_REASON = "The overall sentiment could not be judged: the section judgements failed."
NO_TOPIC = "(topic not given)"
WINNING_SHARE = 0.6  # a label holding at least this share of the judged words is the overall label

JudgeLabel = Literal["positive", "neutral", "negative", "mixed"]

__all__ = [
    "MIN_JUDGED_WORDS",
    "judge_section_group",
    "plan_section_groups",
    "overall_sentiment",
    "report_topic",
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


def _lower_label(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


class SectionJudgement(BaseModel):
    """What the AI answers for one section (the prompt's JSON)."""

    label: JudgeLabel
    confidence: float = Field(ge=0.0, le=1.0)
    justification: str
    evidence_source_ids: list[int] = Field(default_factory=list)

    _label = field_validator("label", mode="before")(classmethod(lambda cls, v: _lower_label(v)))

    @field_validator("justification")
    @classmethod
    def _fit(cls, value: str) -> str:
        return shorten(value)


class BatchItem(SectionJudgement):
    section_id: str


class BatchJudgement(BaseModel):
    """What the AI answers for several sections at once. Entries are checked one by one (see _judge_batch)."""

    sections: list[Any]


class SourceJudgement(BaseModel):
    """What the AI answers for one source."""

    source_id: int
    label: JudgeLabel
    justification: str

    _label = field_validator("label", mode="before")(classmethod(lambda cls, v: _lower_label(v)))

    @field_validator("justification")
    @classmethod
    def _fit(cls, value: str) -> str:
        return shorten(value)


class SourcesJudgement(BaseModel):
    """What the AI answers for all sources of a report. Entries are checked one by one (see _judge_sources)."""

    sources: list[Any]


def check_evidence(label: str, evidence: list[int], cited: list[int]) -> None:
    """Raise ValueError when a positive, negative or mixed answer names no source cited in the section."""
    if label in VERDICT_LABELS and not any(n in cited for n in evidence):
        if not cited:
            raise ValueError(f'this section cites no source, so a "{label}" label has no evidence; use "neutral"')
        raise ValueError(f'a "{label}" label needs evidence_source_ids from the ids cited in this section: {cited}')


def judgement_schema(view: SectionView) -> type[SectionJudgement]:
    """SectionJudgement that also checks the evidence rule for this section, so a bad answer is retried with why."""
    cited = list(view.cited_source_ids)

    class SectionJudgementFor(SectionJudgement):
        @model_validator(mode="after")
        def _evidence(self) -> SectionJudgementFor:
            check_evidence(self.label, self.evidence_source_ids, cited)
            return self

    return SectionJudgementFor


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
        topic=quote_inline(topic) or NO_TOPIC, title=quote_inline(view.title), text_with_markers=quote(view.text)
    )
    try:
        judgement = structured_call(prompt, judgement_schema(view), llm=llm, info=info)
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
    for group in plan_section_groups(views):
        results.update(judge_section_group(group, topic, llm, warnings=warnings, info=info))
    return [results[view.section_id] for view in views]


def plan_section_groups(views: Sequence[SectionView]) -> list[list[SectionView]]:
    """How the sections are judged: empty ones alone (no AI call), short ones up to BATCH_SIZE per call, long ones
    alone. Groups are independent, so they may run in parallel (the analysis graph does)."""
    groups: list[list[SectionView]] = [[v] for v in views if v.is_empty]
    short = [v for v in views if not v.is_empty and v.word_count <= BATCH_MAX_WORDS]
    groups += [short[start : start + BATCH_SIZE] for start in range(0, len(short), BATCH_SIZE)]
    groups += [[v] for v in views if not v.is_empty and v.word_count > BATCH_MAX_WORDS]
    return groups


def judge_section_group(
    group: Sequence[SectionView],
    topic: str,
    llm: Runnable | None = None,
    *,
    warnings: list[str] | None = None,
    info: CallInfo | None = None,
) -> dict[str, SectionSentiment]:
    """The results for one group from plan_section_groups, by section id."""
    if len(group) == 1:
        return {group[0].section_id: section_sentiment(group[0], topic, llm, warnings=warnings, info=info)}
    return _judge_batch(list(group), topic, llm, warnings, info)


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
    failed = {r.section_id for r in section_results or () if not_judged(r)}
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
            reason = SECTIONS_FAILED_REASON if any(sid in failed for sid in section_ids) else ONLY_UNJUDGED_REASON
            results[source.id] = _insufficient_source(source.id, reason, section_ids)
        else:
            to_judge.append(source)
    if to_judge:
        topic = report_topic(report)
        results.update(_judge_sources(topic, to_judge, sentences, cited_in, llm, warnings, info))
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
        failed = any(not_judged(r) for r in section_results)
        return insufficient(OVERALL_ID, OVERALL_FAILED_REASON if failed else NOTHING_JUDGED_REASON)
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
    if judgement.label in VERDICT_LABELS and not evidence:  # judgements are checked before; never filled in here
        _warn(
            warnings, f"Section {view.section_id}: a {judgement.label} judgement without cited evidence; insufficient."
        )
        return insufficient(view.section_id, FAILED_REASON)
    return SectionSentiment(
        section_id=view.section_id,
        label=judgement.label,
        confidence=judgement.confidence,
        justification=judgement.justification,
        evidence_source_ids=evidence,
    )


def insufficient(section_id: str, reason: str) -> SectionSentiment:
    return SectionSentiment(section_id=section_id, label="insufficient", confidence=0.0, justification=shorten(reason))


def not_judged(result: SectionSentiment) -> bool:
    """True for a section the AI failed to judge (as opposed to one too short or empty to judge)."""
    return result.label == "insufficient" and result.justification == FAILED_REASON


def report_topic(report: Report) -> str:
    """What the report is about, for the prompts: its topic, else its title (every report has one)."""
    return (report.topic or "").strip() or report.title.strip() or NO_TOPIC


def quote(text: str) -> str:
    """Report text made safe to put inside <<< >>>: it cannot close the quote."""
    return str(text).replace("<<<", "‹‹‹").replace(">>>", "›››")


def quote_inline(text: str) -> str:
    """A title or topic made safe to put inside "..." on one prompt line: no line breaks, no double quotes."""
    text = " ".join(quote(text).split())
    return text.replace('"', "'").replace("“", "'").replace("”", "'")


def _judge_batch(
    group: list[SectionView],
    topic: str,
    llm: Runnable | None,
    warnings: list[str] | None,
    info: CallInfo | None,
    *,
    second_try: bool = False,
) -> dict[str, SectionSentiment]:
    items = "\n".join(
        prompts.SECTION_BATCH_ITEM.format(
            section_id=quote_inline(v.section_id), title=quote_inline(v.title), text_with_markers=quote(v.text)
        )
        for v in group
    )
    prompt = prompts.SECTION_SENTIMENT_BATCH_PROMPT.format(topic=quote_inline(topic) or NO_TOPIC, sections=items)
    ids = ", ".join(v.section_id for v in group)
    try:
        batch = structured_call(prompt, BatchJudgement, llm=llm, info=info)
    except AI_ERRORS as exc:
        _warn(warnings, f"Sections {ids}: sentiment not judged ({exc.message}); marked insufficient.")
        return {v.section_id: insufficient(v.section_id, FAILED_REASON) for v in group}
    by_id = {v.section_id: v for v in group}
    answers = _check_entries(
        batch.sections, "section_id", lambda key: by_id.get(str(key)), lambda raw, v: _section_entry(raw, v)
    )
    results = {sid: apply_rules(by_id[sid], item, warnings) for sid, item in answers.items()}
    redo = [v for v in group if v.section_id not in results]
    if redo and not second_try:  # ask again, once, only for the entries that were invalid or missing
        if len(redo) == 1:
            results[redo[0].section_id] = section_sentiment(redo[0], topic, llm, warnings=warnings, info=info)
        else:
            results.update(_judge_batch(redo, topic, llm, warnings, info, second_try=True))
    elif redo:
        for view in redo:
            _warn(warnings, f"Section {view.section_id}: no valid answer from the AI; marked insufficient.")
            results[view.section_id] = insufficient(view.section_id, FAILED_REASON)
    return results


def _section_entry(raw: Any, view: SectionView) -> BatchItem:
    item = BatchItem.model_validate(raw)
    check_evidence(item.label, item.evidence_source_ids, view.cited_source_ids)
    return item


def _check_entries(
    entries: list[Any], key: str, find: Callable[[Any], Any], parse: Callable[[Any, Any], Any]
) -> dict[Any, Any]:
    """The valid entries of a batch answer by id: the first valid entry per asked-for id counts; entries that are
    invalid or for ids not asked about are skipped (their ids are asked again by the caller)."""
    valid: dict[Any, Any] = {}
    for raw in entries:
        target = find(raw.get(key)) if isinstance(raw, dict) else None
        if target is None:
            continue
        ident = getattr(target, "section_id", None) or getattr(target, "id", None)
        if ident in valid:
            continue
        try:
            valid[ident] = parse(raw, target)
        except (ValidationError, ValueError, TypeError):
            continue
    return valid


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
            title=quote_inline(view_by_id[r.section_id].title),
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
    topic: str,
    to_judge: list,
    sentences: dict[int, list[tuple[str, str]]],
    cited_in: dict[int, list[str]],
    llm: Runnable | None,
    warnings: list[str] | None,
    info: CallInfo | None,
    *,
    second_try: bool = False,
) -> dict[int, SourceSentiment]:
    blocks = []
    for source in to_judge:
        lines = [prompts.SOURCE_ITEM.format(source_id=source.id, title=quote_inline(source.title or source.url))]
        lines += [
            prompts.SOURCE_SENTENCE.format(section_id=quote_inline(section_id), sentence=quote(sentence))
            for section_id, sentence in sentences.get(source.id, [])
        ]
        blocks.append("\n".join(lines))
    prompt = prompts.SOURCE_SENTIMENT_PROMPT.format(topic=quote_inline(topic), sources="\n".join(blocks))
    ids = ", ".join(str(source.id) for source in to_judge)
    try:
        batch = structured_call(prompt, SourcesJudgement, llm=llm, info=info)
    except AI_ERRORS as exc:
        _warn(warnings, f"Sources {ids}: sentiment not judged ({exc.message}); marked insufficient.")
        return {s.id: _insufficient_source(s.id, SOURCE_FAILED_REASON, cited_in[s.id]) for s in to_judge}
    by_id = {s.id: s for s in to_judge}

    def find(key: Any) -> Any:
        try:
            return by_id.get(int(key))
        except (TypeError, ValueError):
            return None

    answers = _check_entries(batch.sources, "source_id", find, lambda raw, s: SourceJudgement.model_validate(raw))
    results = {
        source_id: SourceSentiment(
            source_id=source_id, label=item.label, justification=item.justification, section_ids=cited_in[source_id]
        )
        for source_id, item in answers.items()
    }
    redo = [s for s in to_judge if s.id not in results]
    if redo and not second_try:  # ask again, once, in one call, only for the entries that were invalid or missing
        results.update(_judge_sources(topic, redo, sentences, cited_in, llm, warnings, info, second_try=True))
    elif redo:
        for source in redo:
            _warn(warnings, f"Source {source.id}: no valid answer from the AI; marked insufficient.")
            results[source.id] = _insufficient_source(source.id, SOURCE_FAILED_REASON, cited_in[source.id])
    return results


def _insufficient_source(source_id: int, reason: str, section_ids: list[str]) -> SourceSentiment:
    return SourceSentiment(
        source_id=source_id, label="insufficient", justification=shorten(reason), section_ids=section_ids
    )


def _warn(warnings: list[str] | None, message: str) -> None:
    logger.info("Analysis: %s", message)
    if warnings is not None:
        warnings.append(message)
