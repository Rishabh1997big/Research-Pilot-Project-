"""E5 (B2): structure and readability score, and the cached coverage check (scripted judge, no network)."""

from __future__ import annotations

import json

from eval.metrics.structure import coverage, structure_score
from tests.eval.fakes import RuleModel, ScriptedModel
from tests.eval.helpers import judge, report


def grades(order=4, clarity=5, no_repetition=3, focus=4) -> str:
    values = {"order": order, "clarity": clarity, "no_repetition": no_repetition, "focus": focus}
    return json.dumps({name: {"score": value, "reason": f"{name} reason"} for name, value in values.items()})


def test_four_scores_their_mean_and_the_plain_counts(tmp_path):
    model = ScriptedModel(replies=[grades()])
    result = structure_score(report(), judge(model, tmp_path))
    assert (result["order"], result["clarity"], result["no_repetition"], result["focus"]) == (4, 5, 3, 4)
    assert result["mean"] == 4.0 and result["reasons"]["focus"] == "focus reason"
    assert result["counts"]["repeated_sentences"] == 0 and "s1" in result["counts"]["words_per_section"]
    prompt = model.calls[0][-1].content
    assert "## Sales\nSales rose 40% in 2025." in prompt and "[1" not in prompt  # citations removed
    assert "No reliable information" not in prompt  # empty sections are not graded
    assert "5 = sections follow a clear logical path" in prompt


def test_a_score_outside_one_to_five_is_retried_once(tmp_path):
    model = ScriptedModel(replies=[grades(order=7), grades(order=2)])
    result = structure_score(report(), judge(model, tmp_path))
    assert len(model.calls) == 2 and result["order"] == 2


def test_two_bad_answers_give_no_score_with_a_reason(tmp_path):
    result = structure_score(report(), judge(ScriptedModel(replies=[grades(order=0)]), tmp_path))
    assert result["mean"] is None and result["error"] == "structure judge: invalid answer"


def test_only_empty_sections_make_no_ai_call(tmp_path):
    data = report()
    for section in data["sections"]:
        section["text"] = "No reliable information found for this section."
    model = ScriptedModel(replies=[grades()])
    result = structure_score(data, judge(model, tmp_path))
    assert model.calls == [] and result["mean"] is None and result["error"] == "no written section to grade"


def test_the_same_report_twice_is_one_ai_call(tmp_path):
    model = ScriptedModel(replies=[grades()])
    structure_score(report(), judge(model, tmp_path))
    structure_score(report(), judge(model, tmp_path))
    assert len(model.calls) == 1


def test_coverage_keeps_its_scoring_and_is_cached(tmp_path):
    aspects = ["sales volume and growth", "charging infrastructure"]
    answer = {"aspects": [{"aspect": "sales volume and growth", "covered": True, "evidence": "40%"},
                          {"aspect": "charging infrastructure", "covered": False}]}  # fmt: skip
    model = RuleModel(rule=lambda prompt: json.dumps(answer))
    first = coverage(report(), aspects, judge(model, tmp_path))
    second = coverage(report(), aspects, judge(model, tmp_path))
    assert (
        first
        == second
        == {"score": 0.5, "covered": ["sales volume and growth"], "missing": ["charging infrastructure"]}
    )
    assert len(model.calls) == 1
    assert "An aspect is COVERED only if the report states at least one concrete fact" in model.calls[0][-1].content


def test_a_coverage_judge_failure_is_an_error_not_a_number(tmp_path):
    result = coverage(report(), ["x"], judge(ScriptedModel(replies=["nope"]), tmp_path))
    assert result["score"] is None and "error" in result
