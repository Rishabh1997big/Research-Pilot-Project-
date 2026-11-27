"""Measure how long the chatbot's search takes (no AI model, no cost). RAGBOT_TASKS.md T13.

    uv run python scripts/measure_latency.py            # first search cold, then 30 searches
    uv run python scripts/measure_latency.py --warm     # warm up first (what the app does at start-up), then the same

Run it twice and compare the "first search" line: that is what the start-up warm-up saves. Uses the real embedding
model, Chroma, hybrid search and the reranker on the sample reports in contracts/samples/, in a temporary data folder
(never data/chatbot). Prints a markdown table.
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["CHATBOT_DATA_DIR"] = tempfile.mkdtemp(prefix="researchpilot-latency-")
os.environ["LANGSMITH_TRACING"] = "false"

import json  # noqa: E402

from app.chatbot import deps  # noqa: E402
from app.chatbot.kb.answer import retrieve_only  # noqa: E402
from app.chatbot.kb.ingest import ingest_report  # noqa: E402
from app.chatbot.kb.schema import parse_report  # noqa: E402
from app.chatbot.warmup import _find_reranker, warm_up  # noqa: E402

QUESTIONS = [
    "Who are the main players in the market?",
    "What are the biggest risks?",
    "How fast is the market expected to grow?",
    "What does government policy say?",
    "What technology is driving adoption?",
    "How many charging stations are there?",
]


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))]


def timed(action) -> tuple[float, object]:  # noqa: ANN001
    started = time.perf_counter()
    result = action()
    return (time.perf_counter() - started) * 1000, result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--warm", action="store_true", help="run the start-up warm-up before timing")
    parser.add_argument("--runs", type=int, default=30)
    args = parser.parse_args()

    build_ms, components = timed(deps.shared_components)
    assert components.embedder is not None and components.store is not None and components.retriever is not None
    samples = sorted((ROOT / "contracts" / "samples").glob("*.json"))
    report_id = ""
    for path in samples:  # ingest all, measure against the biggest
        report = parse_report(json.loads(path.read_text(encoding="utf-8")))
        ingest_report(report, embedder=components.embedder, store=components.store)
        report_id = report_id or report.report_id
        if report.report_id == "8de61c69e6e6":
            report_id = report.report_id
    # The embedder may already be loaded by ingestion above; the point is the FIRST SEARCH of a fresh server, so the
    # warm run warms first and the cold run is measured as the very first search after the components were built.
    warm_ms = None
    if args.warm:
        warm_ms, _ = timed(lambda: warm_up(components))
    first_ms, _ = timed(lambda: retrieve_only(QUESTIONS[0], report_id, components=components))
    runs = [
        timed(lambda q=q: retrieve_only(q, report_id, components=components))[0]
        for q in (QUESTIONS * (args.runs // len(QUESTIONS) + 1))[: args.runs]
    ]
    reranker = _find_reranker(components.retriever)
    print(f"Search latency on {len(samples)} sample reports ({'warmed up' if args.warm else 'not warmed up'})\n")
    print("| Step | ms |\n| --- | --- |")
    print(f"| components built | {build_ms:.0f} |")
    if warm_ms is not None:
        print(f"| warm-up | {warm_ms:.0f} |")
    print(f"| first search | {first_ms:.0f} |")
    print(f"| next {args.runs} searches, p50 | {statistics.median(runs):.0f} |")
    print(f"| next {args.runs} searches, p95 | {percentile(runs, 95):.0f} |")
    print(f"| next {args.runs} searches, max | {max(runs):.0f} |")
    print(f"\nreranker on: {reranker is not None}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
