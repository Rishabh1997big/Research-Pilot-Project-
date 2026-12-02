"""E11: sentiment agreement metrics, the labelling sheet, analysis runs and the recommendation check (fakes only)."""

from __future__ import annotations

import json

import pytest

from eval import sentiment_eval as se
from eval.metrics.sentiment import changed_share, cohen_kappa, confusion, label_scores
from tests.analysis.fakes import RuleModel, verdict
from tests.eval.fakes import RuleModel as JudgeRule
from tests.eval.helpers import judge

# ---- the metrics ----


def test_kappa_removes_the_agreement_chance_would_give():
    # observed 3/4; chance: a says p half the time, b a quarter -> 0.5*0.25 + 0.5*0.75 = 0.5; (0.75-0.5)/(1-0.5)
    assert cohen_kappa(["p", "p", "n", "n"], ["p", "n", "n", "n"]) == 0.5
    assert cohen_kappa(["p", "n"], ["p", "n"]) == 1.0
    assert cohen_kappa(["p", "n"], ["n", "p"]) == -1.0


def test_kappa_edge_cases():
    assert cohen_kappa([], []) is None
    assert cohen_kappa(["neutral"] * 3, ["neutral"] * 3) == 1.0  # one label everywhere, full agreement
    with pytest.raises(ValueError):
        cohen_kappa(["p"], ["p", "n"])


def test_label_scores_accuracy_macro_f1_baseline_and_confusion():
    gold = ["positive", "positive", "positive", "negative"]
    pred = ["positive", "positive", "negative", "negative"]
    s = label_scores(gold, pred)
    assert s["n"] == 4 and s["accuracy"] == 0.75
    assert s["majority_baseline"] == 0.75  # always "positive"
    # positive: p 1, r 2/3 -> f1 0.8; negative: p 1/2, r 1 -> f1 0.6667; macro = mean
    assert s["per_label"]["positive"]["f1"] == 0.8 and s["per_label"]["negative"]["f1"] == 0.6667
    assert s["macro_f1"] == round((0.8 + 0.6667) / 2, 4)
    assert s["confusion"] == {"positive": {"positive": 2, "negative": 1}, "negative": {"positive": 0, "negative": 1}}
    assert label_scores([], [])["accuracy"] is None


def test_confusion_keeps_the_label_order_and_only_used_labels():
    assert list(confusion(["mixed", "neutral"], ["neutral", "neutral"])) == ["neutral", "mixed"]


def test_changed_share_counts_only_items_in_both_runs():
    s = changed_share({"a": "positive", "b": "neutral", "c": "mixed"}, {"a": "positive", "b": "mixed"})
    assert s == {"n": 2, "changed": 1, "share": 0.5, "items": ["b"]}
    assert changed_share({}, {})["share"] is None


# ---- the sheet ----


def test_gold_is_the_shared_or_settled_label_and_the_rest_is_counted_as_pending():
    items = [
        {"id": "1", "a": "positive", "b": "positive", "settled": None},
        {"id": "2", "a": "positive", "b": "mixed", "settled": "mixed"},
        {"id": "3", "a": "positive", "b": "mixed", "settled": None},
        {"id": "4", "a": "neutral", "b": None, "settled": None},
        {"id": "5", "a": None, "b": None, "settled": None},
    ]
    gold, pending = se.gold_labels(items)
    assert gold == {"1": "positive", "2": "mixed"}
    assert pending == {"unlabelled": 1, "one_label": 1, "unsettled": 1}


def test_sheet_items_cover_sections_overall_and_a_fixed_sample_of_sources():
    items = se.sheet_items(["t01"])
    kinds = [i["kind"] for i in items]
    assert kinds.count("section") == 5 and kinds.count("overall") == 1 and kinds.count("source") == 2
    assert items == se.sheet_items(["t01"])  # the same sample every time
    assert all(i["a"] is None and i["b"] is None and i["settled"] is None for i in items)


def test_writing_the_sheet_again_keeps_every_label(tmp_path):
    path = tmp_path / "labels.json"
    se.write_sheet(path, ["t01"])
    data = json.loads(path.read_text())
    data["items"][0].update({"a": "positive", "note": "clear"})
    data["items"].append({"id": "t99/s1", "topic_id": "t99", "kind": "section", "a": "neutral", "b": None,
                          "settled": None, "note": ""})
    path.write_text(json.dumps(data))
    counts = se.write_sheet(path, ["t01"])
    again = json.loads(path.read_text())
    assert again["items"][0]["a"] == "positive" and again["items"][0]["note"] == "clear"
    assert counts["kept_without_report"] == 1 and again["items"][-1]["id"] == "t99/s1"


def test_an_unknown_label_in_the_sheet_is_refused(tmp_path):
    path = tmp_path / "labels.json"
    path.write_text(json.dumps({"items": [{"id": "x", "a": "happy"}]}))
    with pytest.raises(ValueError, match="unknown a label"):
        se.load_sheet(path)


def test_the_booklet_shows_every_item_id_and_the_agent_label_words():
    text = se.booklet(["t01"])
    for item in se.sheet_items(["t01"]):
        assert f"`{item['id']}`" in text
    assert "mostly problems, risks, decline" in text and "[1]" not in text.split("## t01", 1)[1].split("source/")[0]


# ---- analysis runs ----


def neutral_everywhere(prompt: str) -> str:
    return verdict("neutral", [])


def test_a_run_saves_each_topic_once_and_a_second_call_resumes(tmp_path):
    model = RuleModel(rule=neutral_everywhere)
    first = se.run_analysis_on_topics("r1", ["t01", "t02"], llm=model, runs_dir=tmp_path, log=lambda m: None)
    assert first["done"] == 2 and first["calls"] > 0
    calls = len(model.calls)
    second = se.run_analysis_on_topics("r1", ["t01", "t02"], llm=model, runs_dir=tmp_path, log=lambda m: None)
    assert second == {"done": 0, "skipped": 2, "calls": 0} and len(model.calls) == calls
    labels = se.predicted_labels(se.load_run("r1", tmp_path))
    assert labels["t01/s1"] == "neutral" and "t01/overall" in labels


def test_a_run_stops_without_saving_when_the_ai_is_down(tmp_path):
    model = RuleModel(rule=lambda p: ConnectionError("down"))
    with pytest.raises(se.RunStopped):
        se.run_analysis_on_topics("r1", ["t01"], llm=model, runs_dir=tmp_path, log=lambda m: None)
    assert not (tmp_path / "r1" / "t01.json").exists()


def test_a_run_stops_at_the_call_cap_without_saving_a_half_analysis(tmp_path):
    messages = []
    model = RuleModel(rule=neutral_everywhere)
    out = se.run_analysis_on_topics("r1", ["t01"], llm=model, max_calls=2, runs_dir=tmp_path, log=messages.append)
    assert out["done"] == 0 and not (tmp_path / "r1" / "t01.json").exists()
    assert "cap of 2 AI calls" in messages[-1]


# ---- recommendations and the report ----


def saved_run(tmp_path, name="r1", label="positive"):
    folder = tmp_path / name
    folder.mkdir(parents=True)
    analysis = {
        "overall": {"label": label},
        "sections": [{"section_id": "s1", "label": label}, {"section_id": "s2", "label": "neutral"}],
        "sources": [{"source_id": 1, "label": label}],
        "recommendations": [{"kind": "takeaway", "text": "EV sales grow.", "section_ids": ["s1"], "source_ids": [1]},
                            {"kind": "risk", "text": "Batteries catch fire.", "section_ids": ["s2"],
                             "source_ids": [1]}],
    }
    (folder / "t01.json").write_text(json.dumps({"topic_id": "t01", "calls": 6, "analysis": analysis}))


def test_recommendations_are_judged_once_with_the_sections_they_name(tmp_path):
    saved_run(tmp_path)
    model = JudgeRule(rule=lambda p: '{"verdict": "yes", "reason": "ok"}' if "EV sales" in p else
                      '{"verdict": "no", "reason": "not said"}')
    j = judge(model, tmp_path)
    results = se.judge_recommendations("r1", j, runs_dir=tmp_path, log=lambda m: None)
    assert [r["verdict"] for r in results.values()] == ["yes", "no"]
    assert "Market Landscape" in model.prompts()[0]  # the text of section s1 of t01 was given
    se.judge_recommendations("r1", j, runs_dir=tmp_path, log=lambda m: None)
    assert len(model.calls) == 2  # saved results are not asked again


def test_scores_and_markdown_put_it_all_together(tmp_path):
    saved_run(tmp_path, "r1", "positive")
    saved_run(tmp_path, "r2", "mixed")
    (tmp_path / "r1" / "recommendations.json").write_text(json.dumps({
        "t01/rec/1": {"kind": "takeaway", "text": "x", "section_ids": ["s1"], "verdict": "yes", "reason": ""},
        "t01/rec/2": {"kind": "risk", "text": "y", "section_ids": ["s2"], "verdict": "partial", "reason": ""}}))
    sheet = {"items": [
        {"id": "t01/s1", "kind": "section", "a": "positive", "b": "positive", "settled": None},
        {"id": "t01/s2", "kind": "section", "a": "neutral", "b": "mixed", "settled": "mixed"},
        {"id": "t01/overall", "kind": "overall", "a": "positive", "b": None, "settled": None},
        {"id": "t01/source/1", "kind": "source", "a": "positive", "b": "positive", "settled": None}],
        "recommendation_checks": [{"id": "t01/rec/1", "judge": "yes", "person": "yes"}]}
    result = se.scores(sheet, ["r1", "r2"], runs_dir=tmp_path)
    assert result["gold"] == 3 and result["pending"]["one_label"] == 1
    assert result["accuracy"]["section"]["n"] == 2 and result["accuracy"]["section"]["accuracy"] == 0.5
    assert result["agreement"]["section"]["same"] == 1
    assert result["stability"]["section"]["changed"] == 1  # s1 positive -> mixed; s2 neutral both times
    assert result["recommendations"]["supported_share"] == 0.5 and result["recommendations"]["person_agrees"] == 1
    text = se.markdown(result, ["r1", "r2"])
    assert "Confusion table, section" in text and "| section | 2 | 50.0%" in text and "Share changed" in text


def test_the_report_says_what_it_is_waiting_for():
    text = se.markdown(se.scores({"items": []}, []), [])
    assert "Waiting for gold labels" in text and "Waiting for a second analysis run" in text
