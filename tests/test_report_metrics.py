"""Report quality metrics (eval/metrics/report_metrics.py): offline, no AI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.metrics.report_metrics import judge_coverage, measure_report, repeated_sentences, sentences

SAMPLES = Path(__file__).resolve().parents[1] / "contracts" / "samples"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # abbreviations and initials do not end a sentence (these broke E3/E4 claims in the frozen reports)
        ("Despite this, 34% of U.S. CEOs expect a return [5]. Next [2].",
         ["Despite this, 34% of U.S. CEOs expect a return [5].", "Next [2]."]),
        ("Agricultural scientist M. S. Swaminathan is credited [6]. Other [1].",
         ["Agricultural scientist M. S. Swaminathan is credited [6].", "Other [1]."]),
        ("GMV could reach about Rs. 310,485.00 crore [7]. More [1].",
         ["GMV could reach about Rs. 310,485.00 crore [7].", "More [1]."]),
        # a marker written after the full stop cites the sentence before it, not the next one
        ("Sales rose. [1] Prices fell [2].", ["Sales rose. [1]", "Prices fell [2]."]),
        # a malformed, wordless marker piece ("[ [5][6].") joins the sentence it follows
        ("Goals were set. [ [5][6]. The drivers include grid stability. [ [6].",
         ["Goals were set. [ [5][6].", "The drivers include grid stability. [ [6]."]),
        ("One [1].\n\nA new paragraph [2].", ["One [1].", "A new paragraph [2]."]),
    ],
)
def test_sentences_keep_claims_whole(text, expected):
    assert sentences(text) == expected


def _report(*texts: str, statuses: tuple[str, ...] = ()) -> dict:
    return {
        "sections": [
            {"section_id": f"s{i}", "title": f"T{i}", "text": t, "status": status}
            for i, (t, status) in enumerate(zip(texts, statuses or ("written",) * len(texts), strict=True), 1)
        ],
        "sources": [
            {"id": 1, "domain": "a.org"}, {"id": 2, "domain": "a.org"}, {"id": 3, "domain": "b.com"},
        ],
        "verification": {"supported": 3},
        "warnings": ["w"],
    }  # fmt: skip


def test_words_exclude_citation_markers_and_sources_are_counted() -> None:
    m = measure_report(_report("Energy is 30% of costs [1]. Rent is high [2, 3].", "Growth is fast [1]."))
    assert m["words_per_section"] == {"s1": 8, "s2": 3} and m["words_total"] == 11
    assert m["sources"] == 3 and m["cited_sources"] == 3 and m["domains"] == 2
    assert m["max_domain_share"] == round(2 / 3, 3)
    assert m["invalid_citations"] == [] and m["citations_per_100_words"] == round(100 * 4 / 11, 2)


def test_invalid_citations_and_no_info_sections_are_found() -> None:
    m = measure_report(_report("A fact [9].", "No reliable information was found.", statuses=("written", "no_info")))
    assert m["invalid_citations"] == [9] and m["no_info_sections"] == 1


def test_the_same_fact_in_two_sections_is_a_repeat_but_not_within_one_section() -> None:
    fact = "The market will expand from USD 26.6 billion in 2024 to USD 187.7 billion by 2030"
    assert repeated_sentences(_report(f"{fact} [2].", f"Analysts say {fact.lower()} [2].")) != []
    assert repeated_sentences(_report(f"{fact} [2]. {fact} [3].")) == []
    assert repeated_sentences(_report("Short one [1].", "Short one [1].")) == []  # too short to judge


def test_a_sentence_cut_with_an_ellipsis_is_reported() -> None:
    m = measure_report(_report("It covers machine learning, computer vision, natural language... [1] Next fact [2]."))
    assert len(m["cut_off_sentences"]) == 1


def test_every_contract_sample_can_be_measured() -> None:
    for path in SAMPLES.glob("*.json"):
        m = measure_report(json.loads(path.read_text()))
        assert m["invalid_citations"] == [], path.name  # the contract forbids them


def test_coverage_counts_only_aspects_the_judge_marks_covered() -> None:
    reply = 'Sure: {"aspects": [{"aspect": "Market size", "covered": true}, {"aspect": "risks", "covered": false}]}'
    result = judge_coverage(_report("Size is 5 [1]."), ["market size", "risks", "players"], ask=lambda _p: reply)
    assert result["score"] == round(1 / 3, 3) and result["covered"] == ["market size"]
    assert result["missing"] == ["risks", "players"]


def test_coverage_never_invents_a_score_when_the_judge_fails() -> None:
    result = judge_coverage(_report("x [1]."), ["a"], ask=lambda _p: "I cannot help")
    assert result["score"] is None and "error" in result


def test_the_report_text_reaches_the_judge_without_markers() -> None:
    prompts: list[str] = []
    judge_coverage(_report("Energy is 30% [1]."), ["energy"], ask=lambda p: prompts.append(p) or "{}")
    assert "Energy is 30%." in prompts[0] and "[1]" not in prompts[0].split("Report:")[1]
