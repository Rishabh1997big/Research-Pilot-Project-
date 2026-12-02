"""E10: the evaluation report states only what the data shows (its counts are checked against the files)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from eval.datasets import frozen_report, load_qa_set, load_topics

ROOT = Path(__file__).resolve().parents[2]
REPORT = (ROOT / "docs" / "EVALUATION_REPORT.md").read_text(encoding="utf-8")
LEAK = re.compile(r"source_ids|【P\d+】|is_claim|\bS\d{1,2}\b")


def test_the_test_set_counts_match_the_files():
    topics = load_topics()
    kinds = json.loads((ROOT / "eval" / "topic_kinds.json").read_text())
    assert f"{len(topics)} test topics of {len(set(kinds.values()))} kinds" in REPORT
    qa = load_qa_set(require_answers=True)
    assert f"| Chat questions | {len(qa)}:" in REPORT


def test_the_leaked_id_count_matches_the_frozen_reports():
    new = [
        t.id
        for t in load_topics()
        if not json.loads((ROOT / "eval" / "fixtures" / "topic_reports" / f"{t.id}.json").read_text(encoding="utf-8"))[
            "source"
        ].startswith("saved report")
    ]
    leaky = [t for t in new if LEAK.search(" ".join(s["text"] for s in frozen_report(t)["sections"]))]
    assert f"in {len(leaky)} of the {len(new)} new reports" in REPORT


def test_no_comparison_numbers_before_the_final_runs_exist():
    finished = all((ROOT / "eval" / "results" / "runs" / f"{name}.json").exists() for name in ("v1-final", "v2-final"))
    section = REPORT.split("## 3.", 1)[1].split("## 4.", 1)[0]
    if not finished:
        assert "Waiting for the E9 runs" in section and not re.search(r"\d\.\d", section)
