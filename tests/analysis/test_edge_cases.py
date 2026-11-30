"""D8 (A7): edge cases through the whole analysis flow, with fake models (no network, no keys)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.analysis.graph import MAX_SECTION_CHARS, run_analysis
from app.agents.analysis.input import load_report, section_views
from app.agents.analysis.llm import CallInfo
from app.agents.analysis.schema import Analysis
from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from tests.analysis.judges import JudgeModel, full_judge, lexicon_judge

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).parent


@pytest.fixture(autouse=True)
def _no_throttle(monkeypatch):
    monkeypatch.setenv("RA_LLM_RPM", "0")


def report(*texts: str, sources: int = 3, **extra) -> dict:
    return {
        "report_id": "edge",
        "title": "Edge case report",
        "topic": "Edge cases",
        "sections": [
            {"section_id": f"s{i}", "index": i, "title": f"Part {i}", "text": text} for i, text in enumerate(texts, 1)
        ],
        "sources": [
            {"id": n, "url": f"https://example.com/{n}", "title": f"Source {n}"} for n in range(1, sources + 1)
        ],
    } | extra


def analyse(payload: dict, model=None) -> tuple[Analysis, CallInfo, JudgeModel]:
    model = model or full_judge()
    info = CallInfo()
    analysis = run_analysis(load_report(payload), llm=model, info=info)
    Analysis.model_validate(analysis.model_dump())
    return analysis, info, model


SENTENCE = "Electric scooter sales grew strongly in the capital as new charging stations opened near stations [1]. "


def test_one_section_report():
    analysis, info, _ = analyse(report(SENTENCE * 3, sources=1))
    assert [s.section_id for s in analysis.sections] == ["s1"]
    assert analysis.sections[0].label == "positive" and analysis.overall.label == "positive"
    assert analysis.overall.evidence_source_ids == [1]
    assert [s.section_ids for s in analysis.sources] == [["s1"]]
    assert info.calls == 4  # section, sources, overall, recommendations
    assert analysis.warnings == []


def test_conflicting_sources_make_the_section_mixed():
    payload = json.loads((HERE / "fixtures/conflicting_sources.json").read_text(encoding="utf-8"))
    analysis, _, _ = analyse(payload, lexicon_judge())
    s1, s2 = analysis.sections
    assert s1.label == "mixed" and s1.evidence_source_ids == [1, 2]
    assert s2.label == "neutral"
    assert {s.source_id: s.section_ids for s in analysis.sources} == {1: ["s1", "s2"], 2: ["s1", "s2"]}


def test_25_sources_keep_the_designed_number_of_ai_calls():
    payload = json.loads((ROOT / "contracts/samples/edge_25_sources.json").read_text(encoding="utf-8"))
    analysis, info, model = analyse(payload)
    assert len(analysis.sources) == 25
    # 5 short sections in one batch + all 25 sources in one call + overall + recommendations
    assert info.calls == len(model.calls) == 4
    assert sum("how each source is used" in p for p in model.prompts) == 1


def test_a_very_long_section_is_cut_before_the_ai_call_with_a_warning():
    long_text = SENTENCE * 400  # about 40,000 characters
    analysis, _, model = analyse(report(long_text, SENTENCE * 3, sources=1))
    section_prompt = next(p for p in model.prompts if "ONE section" in p and 'Section "Part 1"' in p)
    quoted = section_prompt.split("<<<", 1)[1].rsplit(">>>", 1)[0]
    assert len(quoted) <= MAX_SECTION_CHARS and quoted.endswith(".")
    assert any("Section s1 is very long" in w for w in analysis.warnings)
    recommendations_prompt = next(p for p in model.prompts if "into recommendations" in p)
    assert len(recommendations_prompt) < 3 * MAX_SECTION_CHARS
    views = section_views(load_report(report(long_text, sources=1)))
    assert analysis.sections[0].label == "positive"  # still judged, weighted by its full length
    assert views[0].word_count > 5000


@pytest.mark.parametrize(
    "text",
    [
        "Der Absatz von Elektrorollern stieg im Jahr 2025 um 44 Prozent, vor allem in den großen Städten [1]. "
        "Die Regierung zahlt eine Prämie von 500 Euro pro Fahrzeug, und die Ladepunkte haben sich verdoppelt [2].",
        "2025年、電動スクーターの販売台数は首都圏で大きく増えた。新しい充電所が駅の近くに次々と開設され、利用者の数も増加している[1]。"
        "政府は一台あたり五万円の補助金を支払い、地方でも普及が進んでいる[2]。",
    ],
    ids=["german", "japanese"],
)
def test_non_english_text_gives_a_normal_result(text):
    analysis, info, _ = analyse(report(text, sources=2), lexicon_judge())
    section = analysis.sections[0]
    assert section.label == "positive" and section.evidence_source_ids == [1, 2]
    assert analysis.overall.label == "positive"
    assert any(r.kind == "takeaway" for r in analysis.recommendations)
    assert info.calls == 4


def test_japanese_sentences_are_split_and_counted_as_words():
    from app.agents.analysis.input import sentences_citing, split_sentences

    text = "販売台数は大きく増えた[1]。政府は補助金を支払った[2]。"
    assert split_sentences(text) == ["販売台数は大きく増えた[1]。", "政府は補助金を支払った[2]。"]
    rep = load_report(report(text, sources=2))
    assert sentences_citing(rep)[2] == [("s1", "政府は補助金を支払った[2]。")]
    assert section_views(rep)[0].word_count >= 20  # one word per character, not 1 for the whole text


def test_only_empty_sections_give_insufficient_no_recommendations_and_zero_ai_calls():
    analysis, info, model = analyse(report(NO_INFO_TEXT, FAILED_TEXT, SKIPPED_TEXT))
    assert info.calls == 0 and model.calls == []
    assert analysis.overall.label == "insufficient" and analysis.overall.confidence == 0
    assert all(s.label == "insufficient" for s in analysis.sections)
    assert all(s.label == "insufficient" for s in analysis.sources)
    assert analysis.recommendations == []
    assert any("every section of the report is empty" in w for w in analysis.warnings)


def test_the_call_cap_stops_ai_calls_and_the_run_still_finishes():
    words = " ".join(f"w{i}" for i in range(200))
    payload = report(*[f"{words} grew [1]." for _ in range(5)], sources=1)
    model = full_judge()
    info = CallInfo(max_calls=3)
    analysis = run_analysis(load_report(payload), llm=model, info=info)
    assert info.calls == 3 and len(model.calls) == 3
    assert any("limit on AI calls" in w for w in analysis.warnings)
    Analysis.model_validate(analysis.model_dump())
