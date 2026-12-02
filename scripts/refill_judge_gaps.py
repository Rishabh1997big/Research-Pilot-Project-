"""E9: ask again the judge questions that failed during a run (temporary AI errors), on the same saved reports.

    uv run --group eval python scripts/refill_judge_gaps.py v1-dec v2-dec --max-calls 150

For every finished topic whose judged metrics have gaps (a citation or claim the judge did not answer, a missing
structure or coverage score, a chat question RAGAS could not score), the topic's judged metrics are computed again
from its saved report and chat answers (eval/results/<run>/<topic>.json), with the same judge model and prompts.
Every answer the judge already gave comes from the cache, so only the failed questions are asked again; nothing in
the research, the reports or the prompts changes. The run file and the detail files are updated and saved; the
changed metrics are printed. A topic with no gaps is not touched.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.chat_eval import prepare_env  # noqa: E402

prepare_env()

from eval.config import CACHE_DIR, RESEARCH_CACHE_DIR, RESULTS_DIR  # noqa: E402
from eval.datasets import load_qa_set, load_topics  # noqa: E402
from eval.judge import Judge, JudgeLimitReached  # noqa: E402
from eval.results import TopicResult, load_run, save_run, upsert_topic, write_atomic  # noqa: E402
from eval.run_eval import report_metrics, summarize_run  # noqa: E402

JUDGED = ("citation_validity", "citation_validity_checked", "hallucination_rate", "structure_mean", "coverage")
CHAT_JUDGED = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")


@dataclass
class ReportStages:  # the parts of eval.run_eval.Stages that report_metrics uses
    pages: Any
    judge: Judge
    check_url: Any


def has_gaps(details: dict[str, Any], topic: TopicResult) -> bool:
    if (details.get("citations") or {}).get("counts", {}).get("error"):
        return True
    if (details.get("grounding") or {}).get("counts", {}).get("error"):
        return True
    if any(topic.report_metrics.get(m) is None for m in ("structure_mean", "coverage")):
        return True
    return any(q.get("error") for q in (details.get("chat_quality") or {}).get("questions", []))


def refill_topic(topic: TopicResult, details: dict[str, Any], topic_spec: Any, stages: ReportStages, qa: list,
                 embeddings: Any) -> dict[str, tuple]:  # fmt: skip
    """Recompute the judged metrics in place; returns {metric: (before, after)} for the ones that changed."""
    from eval.chatbot_runner import Outcome
    from eval.metrics.chatbot_metrics import METRICS, chat_quality, references_from_qa

    before = {**topic.report_metrics, **{f"chat.{m}": topic.chatbot_metrics.get(m) for m in CHAT_JUDGED}}
    fresh = TopicResult(topic_id=topic.topic_id, topic=topic.topic, status="done")
    report_metrics(fresh, details["report"], topic_spec, stages, CACHE_DIR / "urls", details)
    topic.report_metrics = fresh.report_metrics
    topic.errors = [e for e in topic.errors if not (e.metric or "").startswith("report_metrics.")] + fresh.errors

    if details.get("chat_outcomes") and any(q.get("error") for q in details["chat_quality"]["questions"]):
        outcomes = [Outcome(**o) for o in details["chat_outcomes"]]
        refs = references_from_qa(q for q in qa if q.topic_id == topic.topic_id)
        quality = chat_quality(outcomes, refs, stages.judge, embeddings=embeddings,
                               backend=details["chat_quality"]["backend"])  # fmt: skip
        details["chat_quality"] = quality.model_dump()
        topic.errors = [e for e in topic.errors if e.metric not in {f"chatbot_metrics.{m}" for m in METRICS}]
        for metric in METRICS:
            value = quality.averages[metric]
            if value is None:
                topic.fail_metric("chatbot_metrics", metric, f"{quality.backend} scored no question for {metric}")
            else:
                topic.set_metric("chatbot_metrics", metric, value)

    after = {**topic.report_metrics, **{f"chat.{m}": topic.chatbot_metrics.get(m) for m in CHAT_JUDGED}}
    return {k: (before.get(k), after.get(k)) for k in after if before.get(k) != after.get(k)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", help="run names, e.g. v1-dec v2-dec")
    parser.add_argument("--max-calls", type=int, default=150, help="cap on new judge calls")
    args = parser.parse_args(argv)

    from eval.chat_eval import make_components
    from eval.chatbot_runner import ExtractiveFakeLLM
    from eval.metrics.citations import default_check, page_finder

    judge = Judge.from_provider(max_calls=args.max_calls)
    stages = ReportStages(pages=page_finder(RESEARCH_CACHE_DIR / "pages"), judge=judge, check_url=default_check())
    embeddings = make_components(ExtractiveFakeLLM()).embedder  # the chat's local embedding model, for RAGAS
    topics = {t.id: t for t in load_topics()}
    qa = load_qa_set(require_answers=True)
    status = 0
    try:
        for run_name in args.runs:
            run = load_run(run_name)
            for topic in [t for t in run.topics if t.status == "done"]:
                path = RESULTS_DIR / run_name / f"{topic.topic_id}.json"
                details = json.loads(path.read_text(encoding="utf-8"))
                if not has_gaps(details, topic):
                    continue
                changed = refill_topic(topic, details, topics[topic.topic_id], stages, qa, embeddings)
                upsert_topic(run, topic)
                write_atomic(path, json.dumps(details, ensure_ascii=False, indent=2, default=str))
                run.summary = summarize_run(run)
                save_run(run)
                print(f"{run_name} {topic.topic_id}: " + (", ".join(f"{k} {a} -> {b}" for k, (a, b) in changed.items())
                                                         or "no change"))  # fmt: skip
    except JudgeLimitReached as exc:
        print(f"Stopped: {exc}. Run again later; finished topics are saved.")
        status = 2
    print("judge:", judge.stats.as_dict())
    return status


if __name__ == "__main__":
    raise SystemExit(main())
