"""C5: the chat scorecard script (made-up result files; no AI, no network)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("chat_scorecard", ROOT / "scripts" / "chat_scorecard.py")
card = importlib.util.module_from_spec(spec)
sys.modules["chat_scorecard"] = card
spec.loader.exec_module(card)


def outcome(qid, kind="answerable", answer="Sales rose 40% [E1].", refused=False, must_refuse=False, **changes):
    data = {"id": qid, "type": kind, "question": f"Question {qid}?", "answer": answer, "refused": refused,
            "source_sections": ["s1"], "contexts": ["Sales rose 40%."], "hit": True, "facts_in_context": True,
            "facts_in_answer": True, "latency_ms": 900.0, "must_refuse": must_refuse, "error": None,
            "sources": [{"number": 3, "section": "Sales", "urls": [], "chunk_id": "c1"}], "expect_no_search": False,
            "searched": True}  # fmt: skip
    return data | changes


def write(tmp_path: Path, name: str, real: bool, reports: dict) -> Path:
    path = tmp_path / name
    payload = {"run": {"real_llm": real}, "reports": {rid: {"outcomes": o} for rid, o in reports.items()}}
    path.write_text(json.dumps(payload))
    return path


def test_scores_reasons_and_the_stand_in_column(tmp_path):
    first = write(tmp_path, "a.json", True, {"r1": [
        outcome("q1"),
        outcome("q2", answer="This is not in the report.", refused=True),  # wrongly refused
        outcome("q3", kind="must_refuse", answer="Not in the report.", refused=True, must_refuse=True, hit=None,
                facts_in_context=None, facts_in_answer=None),
    ]})  # fmt: skip
    second = write(tmp_path, "b.json", True, {"r2": [
        outcome("q4", kind="must_refuse", answer="It was 12% [E7].", must_refuse=True, hit=None,
                facts_in_context=None, facts_in_answer=None),  # answered instead of refusing, cites a missing excerpt
        outcome("q5", facts_in_answer=False),
    ]})  # fmt: skip
    standin = write(tmp_path, "s.json", False, {"r1": [outcome("q1")]})
    real, _ = card.load([first, second])
    text = card.scorecard(real, card.load([standin])[0], "gemini/x", "40")
    assert "Questions: 5 on 2 reports (0 errors)" in text
    assert "| refused when it should | 50.0% | - |" in text
    assert "| refused wrongly | 33.3% | 0.0% |" in text
    assert "### refused a question the report answers (1)" in text
    assert "### answered a question it should have refused (1)" in text
    assert "### the facts reached the AI but are not in the answer (1)" in text
    assert "| answers citing the report | 100.0% | 100.0% |" in text
    assert "| citations point to given excerpts | 66.7% | 100.0% |" in text  # [E7] points to nothing given


def test_a_later_file_replaces_a_reports_earlier_answers(tmp_path):
    old = write(tmp_path, "a.json", True, {"r1": [outcome("q1", facts_in_answer=False)]})
    new = write(tmp_path, "b.json", True, {"r1": [outcome("q1")]})
    real, _ = card.load([old, new])
    assert real["r1"][0]["facts_in_answer"] is True


def test_stand_in_files_are_refused_as_real_ones(tmp_path, monkeypatch):
    path = write(tmp_path, "s.json", False, {"r1": [outcome("q1")]})
    monkeypatch.setattr(sys, "argv", ["chat_scorecard.py", "--real", str(path), "--out", str(tmp_path / "x.md")])
    with pytest.raises(SystemExit, match="real-llm"):
        card.main()
