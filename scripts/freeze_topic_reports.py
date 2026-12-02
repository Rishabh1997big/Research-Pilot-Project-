"""E2: freeze one real report per test topic, for the evaluation (needs the AI keys in .env; costs AI calls).

    uv run python scripts/freeze_topic_reports.py --reuse                       # copy the chosen saved reports
    uv run python scripts/freeze_topic_reports.py --max-calls 450               # write the missing ones
    uv run python scripts/freeze_topic_reports.py --topics t01,t03 --max-calls 60

Every topic in eval/topics.json gets eval/fixtures/topic_reports/<topic_id>.json = {"topic_id", "topic", "source",
"made_at", "metrics", "report"}. Topics already frozen are skipped, so a run that stops (a free limit, --max-calls)
resumes where it stopped. New reports come from run_research_sync with version 2 settings (the self-check on), the
outline approved as proposed, no delivery to the chatbot, and the pages and search results saved in their own cache
(eval/cache/research/), so later evaluation runs can read the same pages. A topic whose report fails is written to
eval/fixtures/topic_reports/freeze_log.json, never hidden. These files are never changed afterwards: a new freeze is
a new folder.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.datasets import load_topics  # noqa: E402

OUT = ROOT / "eval" / "fixtures" / "topic_reports"
CACHE = ROOT / "eval" / "cache" / "research"
LOG = OUT / "freeze_log.json"

# Real reports made on 27-29 Nov 2026 by the research agent on exactly these topics (the best of each: no or few empty
# sections, most sources). Reused instead of spending AI calls on new ones; their pages are not in the eval cache.
REUSE = {
    "t02": "39fe2948d4d0",
    "t07": "cb2fee7f87ad",
    "t17": "0a645c7e21fd",
    "t19": "666e0edbbee4",
    "t23": "e268c375d79f",
    "t24": "f740d0815d05",
    "t27": "c121e94a3539",
    "t29": "05580a1c6e8b",
}
V2 = {"verify_enabled": True, "version_tag": "v2", "kb_mode": "off", "cache_dir": str(CACHE), "cache_mode": "readwrite"}


def path_for(topic_id: str) -> Path:
    return OUT / f"{topic_id}.json"


def save(topic_id: str, topic: str, source: str, report: dict[str, Any], metrics: dict[str, Any]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    record = {
        "topic_id": topic_id,
        "topic": topic,
        "source": source,
        "made_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "metrics": metrics,
        "report": report,
    }
    temporary = path_for(topic_id).with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path_for(topic_id))


def log(entry: dict[str, Any]) -> None:
    entries = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else []
    entries.append({"at": datetime.now(UTC).isoformat(timespec="seconds"), **entry})
    LOG.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def reuse(topics: dict[str, str]) -> None:
    """Copy the chosen saved reports (read only from the chatbot's report registry)."""
    from app.chatbot.config import get_settings
    from app.chatbot.kb.registry import ReportRegistry

    registry = ReportRegistry(get_settings().reports_path)
    for topic_id, report_id in REUSE.items():
        if path_for(topic_id).exists():
            continue
        if not registry.exists(report_id):
            print(f"{topic_id}: saved report {report_id} not found; it will be written new")
            continue
        save(topic_id, topics[topic_id], f"saved report {report_id}", registry.get(report_id).model_dump(), {})
        print(f"{topic_id}: reused saved report {report_id}")


def generate(topics: dict[str, str], wanted: list[str], max_calls: int) -> int:
    from app.agents.research.evaluate import run_research_sync

    used = 0
    for topic_id in wanted:
        if path_for(topic_id).exists():
            continue
        if used >= max_calls:
            print(f"Stopped at the cap of {max_calls} AI calls; run again to carry on.")
            break
        started = time.perf_counter()
        try:
            result = run_research_sync(topics[topic_id], V2)
        except Exception as exc:  # one failing topic must not stop the others
            log({"topic_id": topic_id, "status": "error", "error": type(exc).__name__})
            print(f"{topic_id}: failed ({type(exc).__name__})")
            continue
        seconds = round(time.perf_counter() - started, 1)
        calls = int(result.state_metrics.get("llm_calls", 0))
        used += calls
        if result.report_json and result.status in ("completed", "completed_with_warnings"):
            metrics = {k: v for k, v in result.state_metrics.items() if not k.startswith("section_seconds")}
            save(topic_id, topics[topic_id], "run_research_sync v2", result.report_json, metrics | {"seconds": seconds})
            print(f"{topic_id}: {result.status} in {seconds} s, {calls} AI calls (total {used})", flush=True)
        else:
            log({"topic_id": topic_id, "status": result.status, "warnings": result.warnings[:5], "seconds": seconds})
            print(f"{topic_id}: {result.status}, not frozen (see freeze_log.json)", flush=True)
    return used


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reuse", action="store_true", help="copy the chosen saved reports, then stop")
    parser.add_argument("--topics", help="comma-separated topic ids (default: all)")
    parser.add_argument("--max-calls", type=int, default=450, help="stop starting new topics after this many AI calls")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    topics = {t.id: t.topic for t in load_topics()}
    if args.reuse:
        reuse(topics)
        return 0
    wanted = args.topics.split(",") if args.topics else list(topics)
    unknown = [t for t in wanted if t not in topics]
    if unknown:
        raise SystemExit(f"Unknown topic ids: {', '.join(unknown)}")
    used = generate(topics, wanted, args.max_calls)
    done = sum(1 for t in topics if path_for(t).exists())
    print(f"Frozen: {done} of {len(topics)} topics. AI calls this run: {used}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
