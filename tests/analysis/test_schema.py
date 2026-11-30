"""D1 (A0): the analysis output format and its documented example."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agents.analysis.schema import (
    ANALYSIS_SCHEMA_VERSION,
    MAX_JUSTIFICATION_CHARS,
    MAX_RECOMMENDATION_CHARS,
    Analysis,
    Recommendation,
    SectionSentiment,
    SourceSentiment,
)
from app.chatbot.kb.schema import cited_source_ids, parse_report

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "ANALYSIS.md"
EV_REPORT = ROOT / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json"


def section(**changes) -> dict:
    data = {
        "section_id": "s1",
        "label": "positive",
        "confidence": 0.8,
        "justification": "Sales grew fast.",
        "evidence_source_ids": [1],
    }
    return data | changes


def source(**changes) -> dict:
    data = {"source_id": 1, "label": "neutral", "justification": "Cited for figures.", "section_ids": ["s1"]}
    return data | changes


def recommendation(**changes) -> dict:
    data = {"kind": "takeaway", "text": "Sales grew.", "section_ids": ["s1"], "source_ids": [1]}
    return data | changes


def analysis(**changes) -> dict:
    data = {
        "report_id": "r1",
        "report_version": 2,
        "report_hash": "abc",
        "overall": section(section_id="overall"),
        "sections": [section()],
        "sources": [source()],
        "recommendations": [recommendation(), recommendation(kind="next_step", source_ids=[])],
        "warnings": ["one step failed"],
        "model": "groq/some-model",
        "created_at": "2026-11-30T10:00:00+00:00",
    }
    return data | changes


def doc_example() -> dict:
    blocks = re.findall(r"```json\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S)
    assert len(blocks) == 1, "docs/ANALYSIS.md must hold exactly one JSON example"
    return json.loads(blocks[0])


def test_schema_version_is_one():
    assert ANALYSIS_SCHEMA_VERSION == 1


def test_analysis_round_trips_through_json():
    original = Analysis.model_validate(analysis())
    again = Analysis.model_validate_json(original.model_dump_json())
    assert again == original
    assert json.loads(again.model_dump_json()) == analysis()


def test_report_version_may_be_null():
    assert Analysis.model_validate(analysis(report_version=None)).report_version is None


@pytest.mark.parametrize("model, data", [(SectionSentiment, section()), (SourceSentiment, source())])
def test_justification_limit(model, data):
    model.model_validate(data | {"justification": "x" * MAX_JUSTIFICATION_CHARS})
    with pytest.raises(ValidationError):
        model.model_validate(data | {"justification": "x" * (MAX_JUSTIFICATION_CHARS + 1)})


def test_recommendation_text_limit():
    Recommendation.model_validate(recommendation(text="x" * MAX_RECOMMENDATION_CHARS))
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(text="x" * (MAX_RECOMMENDATION_CHARS + 1)))


@pytest.mark.parametrize("confidence", [0.0, 0.5, 1.0])
def test_confidence_inside_range_accepted(confidence):
    assert SectionSentiment.model_validate(section(confidence=confidence)).confidence == confidence


@pytest.mark.parametrize("confidence", [-0.01, 1.01, 5])
def test_confidence_outside_range_rejected(confidence):
    with pytest.raises(ValidationError):
        SectionSentiment.model_validate(section(confidence=confidence))


def test_unknown_label_rejected():
    with pytest.raises(ValidationError):
        SectionSentiment.model_validate(section(label="happy"))
    with pytest.raises(ValidationError):
        SourceSentiment.model_validate(source(label="happy"))


def test_unknown_recommendation_kind_rejected():
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(kind="idea"))


def test_recommendation_with_empty_section_ids_rejected():
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(section_ids=[]))
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(kind="next_step", section_ids=[], source_ids=[]))


@pytest.mark.parametrize("kind", ["takeaway", "opportunity", "risk"])
def test_only_next_step_may_have_no_sources(kind):
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(kind=kind, source_ids=[]))
    assert Recommendation.model_validate(recommendation(kind="next_step", source_ids=[])).source_ids == []


def test_bad_recommendation_inside_analysis_rejected():
    with pytest.raises(ValidationError):
        Analysis.model_validate(analysis(recommendations=[recommendation(section_ids=[])]))


def test_doc_example_parses_into_analysis():
    example = Analysis.model_validate(doc_example())
    assert example.overall.section_id == "overall"
    assert {r.kind for r in example.recommendations} == {"takeaway", "opportunity", "risk", "next_step"}


def test_doc_example_uses_every_field():
    """The web app is built from this example, so it must show every field of every model."""
    example = doc_example()
    assert set(example) == set(Analysis.model_fields)
    for item in [example["overall"], *example["sections"]]:
        assert set(item) == set(SectionSentiment.model_fields)
    for item in example["sources"]:
        assert set(item) == set(SourceSentiment.model_fields)
    for item in example["recommendations"]:
        assert set(item) == set(Recommendation.model_fields)


def test_doc_example_ids_exist_in_the_report():
    """Never invent: every section id and source id in the example belongs to synthetic-ev-2w.json."""
    report = parse_report(json.loads(EV_REPORT.read_text(encoding="utf-8")))
    example = Analysis.model_validate(doc_example())
    cited = {s.section_id: set(cited_source_ids(s.text)) for s in report.sections}
    source_ids = {s.id for s in report.sources}

    assert example.report_id == report.report_id
    assert [s.section_id for s in example.sections] == [s.section_id for s in report.sections]
    assert set(example.overall.evidence_source_ids) <= source_ids
    for item in example.sections:
        assert set(item.evidence_source_ids) <= cited[item.section_id]
    assert {s.source_id for s in example.sources} <= source_ids
    for item in example.sources:
        assert item.section_ids and all(item.source_id in cited[sid] for sid in item.section_ids)
    for item in example.recommendations:
        assert set(item.section_ids) <= set(cited)
        assert set(item.source_ids) <= set().union(*(cited[sid] for sid in item.section_ids))


# Review fixes: the rules the docs promise, verdicts with evidence, real source ids, no duplicates.


def test_insufficient_means_confidence_zero():
    assert SectionSentiment.model_validate(section(label="insufficient", confidence=0, evidence_source_ids=[]))
    with pytest.raises(ValidationError, match="confidence 0"):
        SectionSentiment.model_validate(section(label="insufficient", confidence=0.4))


@pytest.mark.parametrize("label", ["positive", "negative", "mixed"])
def test_verdict_needs_evidence(label):
    with pytest.raises(ValidationError, match="evidence"):
        SectionSentiment.model_validate(section(label=label, evidence_source_ids=[]))
    assert SectionSentiment.model_validate(section(label=label, evidence_source_ids=[2])).label == label


@pytest.mark.parametrize("label", ["neutral", "insufficient"])
def test_neutral_and_insufficient_may_have_no_evidence(label):
    item = SectionSentiment.model_validate(section(label=label, confidence=0, evidence_source_ids=[]))
    assert item.evidence_source_ids == []


def test_overall_must_be_called_overall():
    with pytest.raises(ValidationError, match="overall"):
        Analysis.model_validate(analysis(overall=section(section_id="s1")))


def test_a_section_cannot_be_called_overall():
    with pytest.raises(ValidationError, match="reserved"):
        Analysis.model_validate(analysis(sections=[section(section_id="overall")]))


def test_duplicate_sections_or_sources_in_analysis_rejected():
    with pytest.raises(ValidationError, match="sections has duplicates: s1"):
        Analysis.model_validate(analysis(sections=[section(), section()]))
    with pytest.raises(ValidationError, match="sources has duplicates: 1"):
        Analysis.model_validate(analysis(sources=[source(), source()]))


@pytest.mark.parametrize("bad", [0, -1])
def test_source_ids_start_at_one(bad):
    with pytest.raises(ValidationError):
        SectionSentiment.model_validate(section(evidence_source_ids=[bad]))
    with pytest.raises(ValidationError):
        SourceSentiment.model_validate(source(source_id=bad))
    with pytest.raises(ValidationError):
        Recommendation.model_validate(recommendation(source_ids=[1, bad]))


def test_duplicate_ids_in_lists_rejected():
    with pytest.raises(ValidationError, match="evidence_source_ids has duplicates: 1"):
        SectionSentiment.model_validate(section(evidence_source_ids=[1, 2, 1]))
    with pytest.raises(ValidationError, match="section_ids has duplicates: s1"):
        SourceSentiment.model_validate(source(section_ids=["s1", "s1"]))
    with pytest.raises(ValidationError, match="section_ids has duplicates: s2"):
        Recommendation.model_validate(recommendation(section_ids=["s2", "s1", "s2"]))
    with pytest.raises(ValidationError, match="source_ids has duplicates: 3"):
        Recommendation.model_validate(recommendation(source_ids=[3, 3]))
