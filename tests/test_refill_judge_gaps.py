"""E9: refilling judge gaps on saved reports (fake judge, no network, no keys)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import refill_judge_gaps as refill  # noqa: E402

from eval import run_eval  # noqa: E402
from eval.datasets import load_qa_set, load_topics  # noqa: E402
from eval.metrics.citations import PageText  # noqa: E402
from eval.results import TopicResult  # noqa: E402

REPORT = Path(__file__).resolve().parents[1] / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json"


def topic_with_gaps() -> tuple[TopicResult, dict]:
    topic = TopicResult(topic_id="t01", topic="x", status="done")
    topic.set_metric("report_metrics", "citation_validity", 0.5)
    topic.fail_metric("report_metrics", "structure_mean", "judge structure (structure-v1): AI call failed")
    details = {"report": json.loads(REPORT.read_text(encoding="utf-8")),
               "citations": {"counts": {"error": 2}}, "grounding": {"counts": {"error": 0}},
               "chat_quality": {"questions": []}}  # fmt: skip
    return topic, details


def test_has_gaps():
    topic, details = topic_with_gaps()
    assert refill.has_gaps(details, topic)

    clean = TopicResult(topic_id="t01", topic="x", status="done")
    clean.set_metric("report_metrics", "structure_mean", 4.0)
    clean.set_metric("report_metrics", "coverage", 1.0)
    assert not refill.has_gaps({"citations": {"counts": {"error": 0}}, "grounding": {"counts": {"error": 0}},
                                "chat_quality": {"questions": [{"error": None}]}}, clean)  # fmt: skip


def test_refill_recomputes_the_judged_metrics_and_clears_their_errors(tmp_path):
    fake = run_eval.fake_stages(tmp_path / "judge")
    stages = refill.ReportStages(pages=lambda url: PageText("page text", "research_cache"), judge=fake.judge,
                                 check_url=lambda url: "ok")  # fmt: skip
    topic, details = topic_with_gaps()
    spec = next(t for t in load_topics() if t.id == "t01")

    changed = refill.refill_topic(topic, details, spec, stages, load_qa_set(), embeddings=None)

    assert topic.report_metrics["structure_mean"] == 4.0 and topic.report_metrics["citation_validity"] == 1.0
    assert not any(e.metric == "report_metrics.structure_mean" for e in topic.errors)
    assert changed["structure_mean"] == (None, 4.0)
    assert details["citations"]["counts"]["error"] == 0
    TopicResult.model_validate(topic.model_dump())  # still a valid result
