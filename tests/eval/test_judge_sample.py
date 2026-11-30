"""E8 (B6): picking judge decisions for a hand check, and the agreement maths (temporary cache; no AI)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from app.agents.research.llm import Throttle
from eval.judge import Judge
from eval.metrics.citations import SupportVerdicts
from eval.metrics.structure import CoverageAnswer, StructureGrades
from tests.eval.fakes import RuleModel

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("judge_sample", ROOT / "scripts" / "judge_sample.py")
judge_sample = importlib.util.module_from_spec(spec)
sys.modules["judge_sample"] = judge_sample
spec.loader.exec_module(judge_sample)

CITATION = (
    'Page "Src": <<<Sales rose 40% in 2025 across India.>>>\nSentences:\n1. Sales rose 40% in 2025.\n2. Ola leads.'
)
COVERAGE = "Aspects:\n- sales\n- policy\n\nReport:\n## Sales\nSales rose 40%."
STRUCTURE = 'grade the structure and readability of a research report titled "EVs". <<<\n## Sales\nSales rose.\n>>>'


def fill_cache(tmp_path: Path, model_name: str = "groq/real") -> Path:
    replies = {
        CITATION: {
            "verdicts": [{"n": 1, "verdict": "yes", "reason": "stated"}, {"n": 2, "verdict": "no", "reason": "x"}]
        },
        COVERAGE: {
            "aspects": [{"aspect": "sales", "covered": True, "evidence": "40%"}, {"aspect": "policy", "covered": False}]
        },
        STRUCTURE: {name: {"score": 4, "reason": name} for name in ("order", "clarity", "no_repetition", "focus")},
    }
    judge = Judge(llm=RuleModel(rule=lambda p: json.dumps(replies[p])), model_name=model_name,
                  cache_dir=tmp_path, throttle=Throttle(0))  # fmt: skip
    judge.ask("citation", "citation-v1", CITATION, SupportVerdicts)
    judge.ask("coverage", "coverage-v1", COVERAGE, CoverageAnswer)
    judge.ask("structure", "structure-v1", STRUCTURE, StructureGrades)
    return tmp_path


def test_every_decision_is_read_from_the_cache_with_what_the_judge_saw(tmp_path):
    found = judge_sample.decisions(fill_cache(tmp_path))
    kinds = [d["kind"] for d in found]
    assert kinds.count("citation") == 2 and kinds.count("coverage") == 2 and kinds.count("structure") == 4
    first = next(d for d in found if d["kind"] == "citation" and d["judge"] == "yes")
    assert first["question"] == "Does the page support: Sales rose 40% in 2025." and "40%" in first["input"]
    assert {d["judge"] for d in found if d["kind"] == "coverage"} == {"covered", "not covered"}


def test_stand_in_answers_are_never_picked(tmp_path):
    assert judge_sample.decisions(fill_cache(tmp_path, model_name="stand-in")) == []


def test_the_same_seed_gives_the_same_sample_covering_every_kind(tmp_path):
    found = judge_sample.decisions(fill_cache(tmp_path))
    first, second = judge_sample.pick(found, 6, seed=3), judge_sample.pick(found, 6, seed=3)
    assert first == second and len(first) == 6 and [d["n"] for d in first] == [1, 2, 3, 4, 5, 6]
    assert {d["kind"] for d in first} == {"citation", "coverage", "structure"}
    assert judge_sample.pick(found, 6, seed=4) != first or len(found) == 6


def test_agreement_uses_the_person_first_then_claude_and_says_when_provisional():
    items = [
        {"kind": "citation", "judge": "yes", "claude": "yes", "person": ""},
        {"kind": "citation", "judge": "no", "claude": "no", "person": "partial"},
        {"kind": "coverage", "judge": "covered", "claude": "covered", "person": "covered"},
        {"kind": "structure", "judge": "4", "claude": "", "person": ""},
    ]
    score = judge_sample.agreement(items)
    assert score["checked"] == 3 and score["by_person"] == 2 and score["provisional"] is True
    assert score["overall"] == round(2 / 3, 3) and score["citation"] == 0.5 and score["coverage"] == 1.0


def test_the_report_says_a_person_must_check_and_lists_every_item(tmp_path):
    found = judge_sample.decisions(fill_cache(tmp_path))
    rounds = [{"round": 1, "seed": 7, "checked_by": "", "items": judge_sample.pick(found, 4, seed=7)}]
    text = judge_sample.markdown(rounds)
    assert "A team member must read every line" in text and "Checked by: (not yet)" in text
    assert text.count("| citation |") + text.count("| coverage |") + text.count("| structure |") == 4
