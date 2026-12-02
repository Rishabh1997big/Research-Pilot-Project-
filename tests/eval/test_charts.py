"""E10: the SVG charts comparing two runs (made-up run files; no AI)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from eval.results import RunResult, TopicResult, save_run

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("make_eval_charts", ROOT / "scripts" / "make_eval_charts.py")
charts = importlib.util.module_from_spec(spec)
sys.modules["make_eval_charts"] = charts
spec.loader.exec_module(charts)


def run_with(name: str, tag: str, validity: float, words: int, tmp_path: Path) -> None:
    run = RunResult(run_name=name, version_tag=tag)
    for topic_id in ("t01", "t03"):
        run.upsert(TopicResult(topic_id=topic_id, topic="x", status="done",
                               report_metrics={"citation_validity": validity, "words_total": words,
                                               "hallucination_rate": 0.1},
                               chatbot_metrics={"faithfulness": 0.9}))  # fmt: skip
    save_run(run, tmp_path)


def test_one_svg_per_family_with_values_titles_and_only_zero_to_one_metrics(tmp_path):
    run_with("v1-x", "v1", 0.6, 800, tmp_path)
    run_with("v2-x", "v2", 0.8, 900, tmp_path)
    written = charts.charts("v1-x", "v2-x", directory=tmp_path, out=tmp_path / "charts")
    assert [p.name for p in written] == ["report_metrics.svg", "chatbot_metrics.svg"]
    svg = written[0].read_text()
    assert svg.startswith("<svg") and "Report quality: v1-x vs v2-x (2 topics)" in svg
    assert ">0.60<" in svg and ">0.80<" in svg  # the value on every bar
    assert "words total" not in svg  # counts are not on a 0 to 1 scale: left to the tables
    assert "hallucination rate (lower is better)" in svg
