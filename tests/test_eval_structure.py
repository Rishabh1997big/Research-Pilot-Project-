"""E5: structure score and coverage with a scripted judge (no network, no keys)."""

import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT
from eval.judge import Judge
from eval.metrics.report_metrics import judge_coverage
from eval.metrics.structure import SECTION_MAX_CHARS, coverage_score, structure_score

FIXTURE = Path(__file__).resolve().parents[1] / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json"


def load_report() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def scores(order=4, clarity=5, repetition=3, focus=4) -> str:
    def one(n, why):
        return {"score": n, "reason": why}

    return json.dumps({"logical_order": one(order, "s4 before s3"), "clarity": one(clarity, "clear"),
                       "no_repetition": one(repetition, "s2 repeats s1"), "section_focus": one(focus, "s5 drifts")})


class Scripted:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def invoke(self, messages, config=None, **kwargs):
        self.prompts.append(str(messages[-1].content) if len(messages) > 1 else str(messages[0].content))
        return AIMessage(content=self.replies.pop(0))


@pytest.fixture
def judge(tmp_path):
    def build(model):
        return Judge(llm=model, model_name="fake/judge", cache_dir=tmp_path / "judge", calls_per_minute=0)

    return build


def test_four_scores_and_their_mean(judge):
    result = structure_score(load_report(), judge(Scripted(scores())))

    assert result.scores == {"logical_order": 4, "clarity": 5, "no_repetition": 3, "section_focus": 4}
    assert result.mean == 4.0
    assert result.reasons["no_repetition"] == "s2 repeats s1"
    assert result.judge_model == "fake/judge" and result.prompt_version == "structure-v1"
    assert set(result.counts) == {"repeated_sentences", "cut_off_sentences", "words_per_section"}
    assert result.error is None


def test_one_call_with_titles_texts_and_the_rubric(judge):
    model = Scripted(scores())
    report = load_report()
    report["sections"][0]["text"] = "Long text [1]. " * 1000
    structure_score(report, judge(model))

    prompt = model.prompts[0]
    assert len(model.prompts) == 1
    assert all(s["title"] in prompt for s in report["sections"])
    assert "5 = sections build on each other" in prompt and "1 = section content has little to do" in prompt
    assert "[1]" not in prompt.split("Sections (title and text")[1]  # citations removed
    assert prompt.count("Long text.") <= SECTION_MAX_CHARS // len("Long text. ") + 1  # the section is cut


@pytest.mark.parametrize("bad", [0, 6, 7])
def test_a_score_outside_one_to_five_is_retried_once(judge, bad):
    model = Scripted(scores(order=bad), scores())
    result = structure_score(load_report(), judge(model))

    assert len(model.prompts) == 2 and "Your last reply was invalid" in model.prompts[1]
    assert result.scores["logical_order"] == 4


def test_out_of_range_twice_gives_null_with_a_reason(judge):
    result = structure_score(load_report(), judge(Scripted(scores(clarity=9), scores(clarity=0))))

    assert result.mean is None and all(v is None for v in result.scores.values())
    assert "invalid answer" in result.error


def test_only_empty_sections_gives_null_and_no_ai_call(judge):
    report = load_report()
    for i, section in enumerate(report["sections"]):
        section["text"] = NO_INFO_TEXT if i % 2 else FAILED_TEXT
    model = Scripted()
    result = structure_score(report, judge(model))

    assert result.mean is None and result.error == "the report has only empty sections"
    assert model.prompts == []


def test_same_input_twice_is_one_ai_call(judge):
    model = Scripted(scores())
    j = judge(model)
    first = structure_score(load_report(), j)
    second = structure_score(load_report(), j)

    assert first == second and len(model.prompts) == 1 and j.stats.cache_hits == 1


# ---- coverage on the E1 judge ----

ASPECTS = ["sales volume and growth", "key manufacturers", "battery recycling"]
COVERAGE_REPLY = json.dumps({"aspects": [
    {"aspect": "sales volume and growth", "covered": True, "evidence": "sold 1,240,000"},
    {"aspect": "Key Manufacturers", "covered": True, "evidence": "Kestrel"},
    {"aspect": "battery recycling", "covered": False, "evidence": ""},
]})  # fmt: skip


def test_coverage_measures_the_same_as_judge_coverage(judge):
    wrapped = coverage_score(load_report(), ASPECTS, judge(Scripted(COVERAGE_REPLY)))
    original = judge_coverage(load_report(), ASPECTS, ask=lambda prompt: COVERAGE_REPLY)

    assert wrapped.score == original["score"] == round(2 / 3, 3)
    assert wrapped.covered == original["covered"] and wrapped.missing == original["missing"]
    assert wrapped.evidence == {"sales volume and growth": "sold 1,240,000", "Key Manufacturers": "Kestrel"}
    assert wrapped.judge_model == "fake/judge" and wrapped.prompt_version == "coverage-v1"


def test_coverage_is_cached_and_fails_soft(judge, tmp_path):
    model = Scripted(COVERAGE_REPLY)
    j = judge(model)
    coverage_score(load_report(), ASPECTS, j)
    coverage_score(load_report(), ASPECTS, j)
    assert len(model.prompts) == 1

    broken = Judge(llm=Scripted("nope", "still nope"), model_name="fake/judge", cache_dir=tmp_path / "other",
                   calls_per_minute=0)  # fmt: skip
    failed = coverage_score(load_report(), ASPECTS, broken)
    assert failed.score is None and "invalid answer" in failed.error


def test_coverage_without_aspects_or_text(judge):
    model = Scripted()
    assert coverage_score(load_report(), [], judge(model)).error == "no expected aspects"
    report = load_report()
    for section in report["sections"]:
        section["text"] = NO_INFO_TEXT
    nothing = coverage_score(report, ASPECTS, judge(model))
    assert nothing.score == 0.0 and nothing.missing == ASPECTS and model.prompts == []
