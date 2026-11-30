"""D3 (A2): the sentiment of each report section.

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
- an unusable AI answer (invalid twice) or no AI at all gives "insufficient" and a warning, never an error.
The section text reaches the AI as quoted data; an instruction written inside it changes nothing in these rules.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.input import SectionView
from app.agents.analysis.prompts import SECTION_SENTIMENT_PROMPT
from app.agents.analysis.schema import MAX_JUSTIFICATION_CHARS, VERDICT_LABELS, Label, SectionSentiment

SHORT_SECTION_WORDS = 25
EMPTY_REASON = "This section has no content to judge."
SHORT_REASON = "This section is too short to judge."
UNJUDGED_REASON = "This section could not be judged."
NO_EVIDENCE_REASON = "This section cites no source that could back a judgement."

__all__ = ["SHORT_SECTION_WORDS", "fit", "insufficient", "section_sentiment", "sections_sentiment"]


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
    verdict = ctx.ask(_prompt(view, topic), SectionVerdict)
    if verdict is None:
        if not ctx.unavailable:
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


def insufficient(section_id: str, reason: str) -> SectionSentiment:
    return SectionSentiment(section_id=section_id, label="insufficient", confidence=0.0, justification=fit(reason))


def fit(text: str, limit: int = MAX_JUSTIFICATION_CHARS) -> str:
    """`text` on one line, cut at a word to at most `limit` characters (with "..." when cut)."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 3].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{cut}..."


def _prompt(view: SectionView, topic: str) -> str:
    return SECTION_SENTIMENT_PROMPT.format(
        topic=_quoted(topic), title=_quoted(view.title), text=_quoted(view.text, keep_lines=True)
    )


def _quoted(text: str, keep_lines: bool = False) -> str:
    """Report text for the prompt: the <<< >>> fences cannot be closed from inside it."""
    text = str(text).replace("<<<", "<< <").replace(">>>", "> >>")
    return text.strip() if keep_lines else " ".join(text.split()).replace('"', "'")
