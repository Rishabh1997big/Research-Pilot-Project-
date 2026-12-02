"""E10: the report's tables come from the run files, and a report is checked against them (no network)."""

import json
import sys
from pathlib import Path

import pytest

from eval.report_tables import check_report, family_table, kind_table
from eval.results import RunResult, TopicResult, load_run

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs" / "EVALUATION_REPORT.md"
KINDS = {"t01": "market", "t02": "market", "t03": "history"}


def run(name: str, tag: str, cv: dict[str, float | None]) -> RunResult:
    topics = []
    for tid, value in cv.items():
        t = TopicResult(topic_id=tid, topic=f"Topic {tid}", status="done")
        if value is None:
            t.fail_metric("report_metrics", "citation_validity", "judge failed")
        else:
            t.set_metric("report_metrics", "citation_validity", value)
        t.set_metric("report_metrics", "hallucination_rate", 0.1)
        topics.append(t)
    return RunResult(run_name=name, version_tag=tag, topics=topics)


A = run("a", "v1", {"t01": 0.5, "t02": 0.7, "t03": None})
B = run("b", "v2", {"t01": 0.8, "t02": 0.9, "t03": 0.6})


def test_family_table_uses_the_mean_over_common_topics():
    table = family_table(A, B, "citations")

    assert "| Citation validity | 0.6 | 0.767 | +0.167 |" in table  # v1: t01, t02 (t03 null); v2: all three
    assert "| Hallucination rate | 0.1 | 0.1 | 0 |" in table
    assert "| Citation validity (checkable only) | - | - | - |" in table


def test_kind_table_groups_topics_by_kind():
    table = kind_table(A, B, "citations", KINDS)

    assert "| market: Citation validity | 0.6 | 0.85 | +0.25 |" in table
    assert "| history: Citation validity | - | 0.6 | - |" in table


def test_check_report_accepts_generated_tables_and_catches_a_changed_number():
    report = "# Report\n\n" + family_table(A, B, "citations") + "\n\n" + kind_table(A, B, "citations", KINDS)
    assert check_report(report, A, B, KINDS) == []

    tampered = report.replace("| Citation validity | 0.6 | 0.767 |", "| Citation validity | 0.6 | 0.8 |")
    problems = check_report(tampered, A, B, KINDS)
    assert len(problems) == 1 and "Citation validity" in problems[0] and "0.767" in problems[0]


def test_rows_that_are_not_metrics_are_ignored():
    assert check_report("| Topic | Kind | Why | x |\n|---|---|---|---|\n| t01 | market | big | y |", A, B) == []


def test_the_charts_have_one_png_per_family(tmp_path):
    pytest.importorskip("matplotlib")  # the optional eval group
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_eval_charts

    from eval.results import save_run

    save_run(A, tmp_path)
    save_run(B, tmp_path)
    assert make_eval_charts.main(["a", "b", "--results-dir", str(tmp_path), "--out", str(tmp_path / "charts")]) == 0
    from eval.report_tables import FAMILIES

    assert sorted(p.stem for p in (tmp_path / "charts").glob("*.png")) == sorted(FAMILIES)


@pytest.mark.skipif(not REPORT.exists(), reason="docs/EVALUATION_REPORT.md is written after the real runs (E9)")
def test_the_committed_report_matches_the_committed_run_files():
    kinds = json.loads((ROOT / "eval" / "topic_kinds.json").read_text(encoding="utf-8"))
    a, b = load_run("v1-dec"), load_run("v2-dec")

    assert check_report(REPORT.read_text(encoding="utf-8"), a, b, kinds) == []
