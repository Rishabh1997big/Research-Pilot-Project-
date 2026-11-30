"""D5 (A4): overall sentiment (fake model, no network, no keys)."""

from __future__ import annotations

import json

from app.agents.analysis.context import UNAVAILABLE_WARNING, AnalysisContext
from app.agents.analysis.input import SectionView
from app.agents.analysis.schema import SectionSentiment
from app.agents.analysis.sentiment import NOTHING_JUDGED_REASON, OVERALL_FALLBACK_WARNING, overall_sentiment
from tests.analysis.fakes import RuleModel, ScriptedModel

REASON = json.dumps({"justification": "Most of the report describes growth."})


def view(section_id: str, words: int) -> SectionView:
    text = " ".join(["word"] * words)
    return SectionView(
        section_id=section_id, index=int(section_id[1:]), title=f"Title {section_id}", text=text, text_plain=text,
        cited_source_ids=[1, 2, 3], word_count=words, is_empty=False,
    )  # fmt: skip


def result(section_id: str, label: str, evidence: list[int] | None = None) -> SectionSentiment:
    if label == "insufficient":
        return SectionSentiment(section_id=section_id, label=label, confidence=0, justification="Too short.")
    ev = evidence if evidence is not None else ([] if label == "neutral" else [int(section_id[1:])])
    return SectionSentiment(
        section_id=section_id, label=label, confidence=0.8, justification="R.", evidence_source_ids=ev
    )


def run(labels: list[tuple[str, int]], model=None):
    views = [view(f"s{i}", words) for i, (_, words) in enumerate(labels, start=1)]
    results = [result(f"s{i}", label) for i, (label, _) in enumerate(labels, start=1)]
    model = model or ScriptedModel(replies=[REASON])
    ctx = AnalysisContext(llm=model)
    return overall_sentiment(results, views, ctx, topic="EVs"), ctx, model


def test_all_positive_is_positive_with_the_ai_reason():
    overall, ctx, model = run([("positive", 100), ("positive", 50)])
    assert (overall.section_id, overall.label, overall.confidence) == ("overall", "positive", 1.0)
    assert overall.justification == "Most of the report describes growth."
    assert overall.evidence_source_ids == [1, 2]
    assert len(model.calls) == 1 and ctx.warnings == []


def test_two_equal_halves_are_mixed():
    overall, *_ = run([("positive", 100), ("negative", 100)])
    assert (overall.label, overall.confidence) == ("mixed", 0.5)
    assert overall.evidence_source_ids == [1, 2]  # a split is backed by every section with a verdict


def test_one_long_negative_section_outweighs_three_short_positive_ones():
    overall, *_ = run([("positive", 30), ("negative", 400), ("positive", 30), ("positive", 30)])
    assert overall.label == "negative" and overall.evidence_source_ids == [2]
    assert overall.confidence == round(400 / 490, 2)


def test_exactly_sixty_percent_wins():
    overall, *_ = run([("positive", 60), ("negative", 40)])
    assert overall.label == "positive"


def test_insufficient_sections_weigh_nothing():
    overall, *_ = run([("insufficient", 1000), ("neutral", 50)])
    assert (overall.label, overall.evidence_source_ids) == ("neutral", [])


def test_mixed_biggest_in_a_split_is_backed_by_every_verdict_section():
    overall, *_ = run([("mixed", 50), ("positive", 40), ("neutral", 30)])
    assert overall.label == "mixed" and overall.evidence_source_ids == [1, 2]


def test_all_empty_is_insufficient_with_no_ai_call():
    model = ScriptedModel(replies=[REASON])
    overall, ctx, _ = run([("insufficient", 10), ("insufficient", 10)], model)
    assert (overall.label, overall.confidence, overall.justification) == ("insufficient", 0.0, NOTHING_JUDGED_REASON)
    assert model.calls == [] and ctx.requests == 0


def test_ai_failure_gives_the_plain_sentence_and_a_warning():
    overall, ctx, model = run([("positive", 100), ("positive", 80), ("negative", 10)], ScriptedModel(replies=["x"]))
    assert overall.label == "positive" and len(model.calls) == 2
    assert overall.justification == "2 of 3 judged sections are positive."
    assert ctx.warnings == [OVERALL_FALLBACK_WARNING]


def test_ai_failure_on_a_split_names_the_labels():
    overall, *_ = run([("positive", 50), ("negative", 50), ("neutral", 10)], ScriptedModel(replies=["x"]))
    assert overall.justification == "The sections point different ways: 1 positive, 1 negative, 1 neutral."


def test_the_ai_cannot_change_the_label():
    reply = json.dumps({"justification": "Overall this is negative.", "label": "negative"})
    overall, *_ = run([("positive", 100)], ScriptedModel(replies=[reply]))
    assert overall.label == "positive"


def test_the_prompt_has_labels_and_reasons_not_the_report_text():
    overall, _, model = run([("positive", 100), ("neutral", 20)])
    prompt = model.calls[0][-1].content
    assert 'The overall label is already decided: "positive"' in prompt
    assert 's1 "Title s1": positive - R.' in prompt and 's2 "Title s2": neutral - R.' in prompt
    assert "word word" not in prompt


def test_ai_down_uses_the_plain_sentence_with_only_the_run_warning():
    overall, ctx, _ = run([("positive", 100)], RuleModel(rule=lambda p: ConnectionError("down")))
    assert overall.justification == "1 of 1 judged sections are positive."
    assert ctx.warnings == [UNAVAILABLE_WARNING]
