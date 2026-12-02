"""D3, D4 and D5 (A2, A3, A4): the sentiment of each report section, of each source, and of the whole report.

    ctx = AnalysisContext()                                    # app.agents.analysis.context
    result = section_sentiment(view, report.topic, ctx)        # one SectionSentiment, never raises
    results = sections_sentiment(views, report.topic, ctx)     # all sections, in report order

One AI call per section with content (the prompt is SECTION_SENTIMENT_PROMPT in prompts.py, word for word from the
task file). The rules below are applied in code, after the AI, so they hold whatever the AI answers:
- an empty section (one of the fixed texts) is "insufficient" with confidence 0, and the AI is not asked;
- evidence_source_ids keeps only sources the section really cites. When the AI names none of them for a positive,
  negative or mixed label, the section's own cited sources are used; a section that cites nothing cannot back such a
  label and becomes "insufficient";
- a section under SHORT_SECTION_WORDS words is "insufficient" unless the AI calls it "neutral";
- an unusable AI answer (invalid twice) or no AI at all gives "insufficient" and a warning, never an error;
- a section over MAX_SECTION_CHARS characters is cut (at a sentence or word) before the AI call, with a warning.
The section text reaches the AI as quoted data; an instruction written inside it changes nothing in these rules.

D4, per source:

    sources = source_sentiment(report, views, section_results, ctx)   # one SourceSentiment per report source

How each source is used: the tone of the sentences that cite it (sentences_citing from input.py), all sources judged
in ONE AI call per report (SOURCE_SENTIMENT_PROMPT), with the same labels. Without an AI call:
- a source the text never cites is "insufficient";
- a source cited only in empty or "insufficient" sections is "insufficient" (nothing judged there to go on).
Only the report's own sources are analysed (broken ones are not in the report). section_ids lists every section
citing the source. An unusable answer (invalid twice) marks the waiting sources "insufficient" with a warning; a
source the AI leaves out is "insufficient" too, and ids the AI makes up are ignored. Each source sends at most
MAX_SENTENCES_PER_SOURCE sentences of at most MAX_SENTENCE_CHARS characters, so 25 sources stay one small call.
"""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.input import SectionView, sentences_citing
from app.agents.analysis.prompts import OVERALL_REASON_PROMPT, SECTION_SENTIMENT_PROMPT, SOURCE_SENTIMENT_PROMPT
from app.agents.analysis.schema import (
    MAX_JUSTIFICATION_CHARS,
    OVERALL_ID,
    VERDICT_LABELS,
    Label,
    SectionSentiment,
    SourceSentiment,
)
from app.chatbot.kb.schema import Report

SHORT_SECTION_WORDS = 25
MAX_SECTION_CHARS = 6000  # a section longer than this is cut before the AI sees it (real sections: under 2,500)
EMPTY_REASON = "This section has no content to judge."
SHORT_REASON = "This section is too short to judge."
UNJUDGED_REASON = "This section could not be judged."
NO_EVIDENCE_REASON = "This section cites no source that could back a judgement."

MAX_SENTENCES_PER_SOURCE = 3
MAX_SENTENCE_CHARS = 300
UNCITED_REASON = "The report text does not cite this source."
UNJUDGED_SECTIONS_REASON = "This source is cited only in sections that could not be judged."
SOURCE_UNJUDGED_REASON = "This source could not be judged."

OVERALL_SHARE = 0.6
NOTHING_JUDGED_REASON = "No section had enough content to judge."
OVERALL_FALLBACK_WARNING = "The overall reason was written without the AI (its answer was not usable)."

__all__ = [
    "SHORT_SECTION_WORDS",
    "fit",
    "insufficient",
    "overall_sentiment",
    "quoted",
    "section_sentiment",
    "sections_sentiment",
    "shorten",
    "source_sentiment",
]


class SectionVerdict(BaseModel):
    """What the AI is asked for. Loose on purpose: limits are applied in code, so a long reason is cut, not retried."""

    model_config = ConfigDict(extra="ignore")

    label: Label
    confidence: float = 0.0
    justification: str = ""
    evidence_source_ids: list[int] = Field(default_factory=list)


def section_sentiment(view: SectionView, topic: str, ctx: AnalysisContext) -> SectionSentiment:
    """The sentiment of one section (see the module docstring for the rules)."""
    if view.is_empty:
        return insufficient(view.section_id, EMPTY_REASON)
    text = view.text
    if len(text) > MAX_SECTION_CHARS:
        text = shorten(text, MAX_SECTION_CHARS)
        ctx.warn(f"Section {view.section_id} is very long; only its first {MAX_SECTION_CHARS} characters were judged.")
    verdict = ctx.ask(_prompt(view, topic, text), SectionVerdict)
    if verdict is None:
        if not ctx.skipping:
            ctx.warn(f"Section {view.section_id} could not be judged: the AI answer was not usable.")
        return insufficient(view.section_id, UNJUDGED_REASON)
    if view.word_count < SHORT_SECTION_WORDS and verdict.label != "neutral":
        return insufficient(view.section_id, SHORT_REASON)
    if verdict.label == "insufficient":
        return insufficient(view.section_id, fit(verdict.justification) or UNJUDGED_REASON)
    cited = view.cited_source_ids
    evidence = [n for n in dict.fromkeys(verdict.evidence_source_ids) if n in cited]
    if verdict.label in VERDICT_LABELS and not evidence:
        if not cited:
            return insufficient(view.section_id, NO_EVIDENCE_REASON)
        evidence = list(cited)
    return SectionSentiment(
        section_id=view.section_id,
        label=verdict.label,
        confidence=min(max(float(verdict.confidence), 0.0), 1.0),
        justification=fit(verdict.justification) or f"The section reads as {verdict.label}.",
        evidence_source_ids=evidence,
    )


def sections_sentiment(views: list[SectionView], topic: str, ctx: AnalysisContext) -> list[SectionSentiment]:
    """Every section, one after another, in report order (the D7 graph runs them in parallel instead)."""
    return [section_sentiment(view, topic, ctx) for view in views]


class SourceVerdict(BaseModel):
    model_config = ConfigDict(extra="ignore")

    source_id: int
    label: Label
    justification: str = ""


class SourceVerdicts(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sources: list[SourceVerdict]


def source_sentiment(
    report: Report,
    views: list[SectionView],
    section_results: list[SectionSentiment] | None,
    ctx: AnalysisContext,
) -> list[SourceSentiment]:
    """One SourceSentiment per report source, in source id order (see the module docstring for the rules).

    `section_results` are D3's labels; None means every section with content counts as judged."""
    if section_results is None:
        judged = {v.section_id for v in views if not v.is_empty}
    else:
        judged = {r.section_id for r in section_results if r.label != "insufficient"}
    results: dict[int, SourceSentiment] = {}
    waiting: dict[int, tuple[list[str], list[str]]] = {}  # source id -> (section ids, sentences to judge)
    for source_id, pairs in sentences_citing(report).items():
        section_ids = list(dict.fromkeys(section_id for section_id, _ in pairs))
        usable = [sentence for section_id, sentence in pairs if section_id in judged]
        if not pairs:
            results[source_id] = _source_insufficient(source_id, section_ids, UNCITED_REASON)
        elif not usable:
            results[source_id] = _source_insufficient(source_id, section_ids, UNJUDGED_SECTIONS_REASON)
        else:
            waiting[source_id] = (section_ids, usable)
    if waiting:
        answers = _judge_sources(report, waiting, ctx)
        for source_id, (section_ids, _) in waiting.items():
            answer = answers.get(source_id)
            if answer is None or answer.label == "insufficient":
                reason = fit(answer.justification) if answer else ""
                results[source_id] = _source_insufficient(source_id, section_ids, reason or SOURCE_UNJUDGED_REASON)
            else:
                results[source_id] = SourceSentiment(
                    source_id=source_id,
                    label=answer.label,
                    justification=fit(answer.justification) or f"Cited in {answer.label} statements.",
                    section_ids=section_ids,
                )
    return [results[source_id] for source_id in sorted(results)]


def _judge_sources(
    report: Report, waiting: dict[int, tuple[list[str], list[str]]], ctx: AnalysisContext
) -> dict[int, SourceVerdict]:
    titles = {source.id: source.title for source in report.sources}
    blocks = []
    for source_id, (_, sentences) in waiting.items():
        lines = [f"- {quoted(fit(s, MAX_SENTENCE_CHARS))}" for s in sentences[:MAX_SENTENCES_PER_SOURCE]]
        blocks.append(f'[{source_id}] "{quoted(titles.get(source_id, ""))}"\n' + "\n".join(lines))
    prompt = SOURCE_SENTIMENT_PROMPT.format(topic=quoted(report.topic), sources="\n\n".join(blocks))
    reply = ctx.ask(prompt, SourceVerdicts)
    if reply is None:
        if not ctx.skipping:
            ctx.warn("The sources could not be judged: the AI answer was not usable.")
        return {}
    answers: dict[int, SourceVerdict] = {}
    for answer in reply.sources:
        if answer.source_id in waiting:  # made-up ids are ignored
            answers.setdefault(answer.source_id, answer)
    missing = [n for n in waiting if n not in answers]
    if missing:
        ids = ", ".join(f"[{n}]" for n in missing)
        ctx.warn(f"The AI did not judge source(s) {ids}; they are marked as not judged.")
    return answers


class OverallReason(BaseModel):
    model_config = ConfigDict(extra="ignore")

    justification: str


def overall_sentiment(
    section_results: list[SectionSentiment], views: list[SectionView], ctx: AnalysisContext, topic: str = ""
) -> SectionSentiment:
    """The sentiment of the whole report (see the module docstring for the rules)."""
    words = {v.section_id: max(v.word_count, 1) for v in views}
    judged = [r for r in section_results if r.label != "insufficient"]
    weights: Counter[str] = Counter()
    for result in judged:
        weights[result.label] += words.get(result.section_id, 1)
    total = sum(weights.values())
    if not total:
        return insufficient(OVERALL_ID, NOTHING_JUDGED_REASON)
    top_label, top_weight = max(weights.items(), key=lambda item: item[1])  # first of equals, in section order
    share = top_weight / total
    split = share < OVERALL_SHARE
    label = "mixed" if split else top_label
    backing = [r for r in judged if (r.label in VERDICT_LABELS if split else r.label == label)]
    evidence = list(dict.fromkeys(n for r in backing for n in r.evidence_source_ids))
    if label in VERDICT_LABELS and not evidence:  # cannot happen with valid section results; never fail on it
        evidence = list(dict.fromkeys(n for r in judged for n in r.evidence_source_ids))
        if not evidence:
            label = "neutral"
    reason = _overall_reason(label, section_results, views, ctx, topic)
    return SectionSentiment(
        section_id=OVERALL_ID,
        label=label,
        confidence=round(share, 2),
        justification=reason or _plain_reason(label, judged),
        evidence_source_ids=evidence,
    )


def _overall_reason(
    label: str, results: list[SectionSentiment], views: list[SectionView], ctx: AnalysisContext, topic: str
) -> str:
    titles = {v.section_id: v.title for v in views}
    lines = [
        f'{r.section_id} "{quoted(titles.get(r.section_id, ""))}": {r.label} - {quoted(r.justification)}'
        for r in results
    ]
    prompt = OVERALL_REASON_PROMPT.format(topic=quoted(topic), label=label, verdicts="\n".join(lines))
    reply = ctx.ask(prompt, OverallReason)
    reason = fit(reply.justification) if reply else ""
    if not reason and not ctx.skipping:
        ctx.warn(OVERALL_FALLBACK_WARNING)
    return reason


def _plain_reason(label: str, judged: list[SectionSentiment]) -> str:
    counts = Counter(r.label for r in judged)
    if counts[label]:
        return f"{counts[label]} of {len(judged)} judged sections are {label}."
    parts = ", ".join(f"{n} {name}" for name, n in counts.most_common())
    return fit(f"The sections point different ways: {parts}.")


def _source_insufficient(source_id: int, section_ids: list[str], reason: str) -> SourceSentiment:
    return SourceSentiment(
        source_id=source_id, label="insufficient", justification=fit(reason), section_ids=section_ids
    )


def insufficient(section_id: str, reason: str) -> SectionSentiment:
    return SectionSentiment(section_id=section_id, label="insufficient", confidence=0.0, justification=fit(reason))


def fit(text: str, limit: int = MAX_JUSTIFICATION_CHARS) -> str:
    """`text` on one line, cut at a word to at most `limit` characters (with "..." when cut)."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{cut}..."


def _prompt(view: SectionView, topic: str, text: str) -> str:
    return SECTION_SENTIMENT_PROMPT.format(
        topic=quoted(topic), title=quoted(view.title), text=quoted(text, keep_lines=True)
    )


def shorten(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters, after the last full sentence that fits (else at a word), plus "..."."""
    if len(text) <= limit:
        return text
    head = text[: limit - 4]
    end = max(head.rfind(". "), head.rfind(".\n"), head.rfind("] "))
    cut = head[: end + 1] if end > limit // 2 else head.rsplit(" ", 1)[0]
    return cut.rstrip() + " ..."


def quoted(text: str, keep_lines: bool = False) -> str:
    """Report text for the prompt: the <<< >>> fences cannot be closed from inside it."""
    text = str(text).replace("<<<", "<< <").replace(">>>", "> >>")
    return text.strip() if keep_lines else " ".join(text.split()).replace('"', "'")
