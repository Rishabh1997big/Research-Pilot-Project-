"""RA17: run the research agent on the test topics as v1 (no verifier) and v2 (with verifier) and compare.

    uv run python scripts/research_compare.py --max-topics 3
    uv run python scripts/research_compare.py --results eval/results/research_20261201T100000.json   # resume

For each topic and version it stores the report JSON and the metrics in eval/results/research_<timestamp>.json and
prints a table of status, sections, sources, claims_dropped, latency_s and llm_calls. Topics already in the results
file are skipped, so a run stopped by a rate limit can be resumed. Both versions use the same frozen cache
(cache_mode readonly) after the first, so they read the same pages.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

VERSIONS: dict[str, dict[str, Any]] = {
    "v1": {"verify_enabled": False, "version_tag": "v1"},
    "v2": {"verify_enabled": True, "version_tag": "v2"},
}
COLUMNS = ("topic_id", "version", "status", "sections", "sources", "claims_dropped", "latency_s", "llm_calls")


def compare(
    topics: list[dict[str, str]],
    results_path: Path,
    *,
    max_topics: int | None = None,
    run: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run every (topic, version) not yet in results_path; save after each one. Returns the results."""
    if run is None:
        from app.agents.research.evaluate import run_research_sync as run
    results: dict[str, Any] = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}
    results.setdefault("runs", {})
    for topic in topics[:max_topics]:
        for version, overrides in VERSIONS.items():
            key = f"{topic['id']}:{version}"
            if key in results["runs"]:
                continue
            result = run(topic["topic"], overrides)
            results["runs"][key] = {
                "topic_id": topic["id"],
                "topic": topic["topic"],
                "version": version,
                "status": result.status,
                "report": result.report_json,
                "metrics": result.state_metrics,
            }
            results_path.parent.mkdir(parents=True, exist_ok=True)
            results_path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    return results


def table(results: dict[str, Any]) -> str:
    rows = [COLUMNS]
    for entry in results.get("runs", {}).values():
        report = entry.get("report") or {}
        metrics = entry.get("metrics") or {}
        rows.append(
            (
                entry["topic_id"],
                entry["version"],
                entry["status"],
                str(len(report.get("sections", []))),
                str(len(report.get("sources", []))),
                str(int(metrics.get("claims_dropped", 0))),
                f"{metrics.get('latency_s', 0):.1f}",
                str(int(metrics.get("llm_calls", 0))),
            )
        )
    widths = [max(len(str(row[i])) for row in rows) for i in range(len(COLUMNS))]
    return "\n".join("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)) for row in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--max-topics", type=int, default=None)
    parser.add_argument("--results", type=Path, default=None, help="results file to resume (default: a new one)")
    args = parser.parse_args(argv)

    from eval.datasets import load_topics

    topics = [{"id": t.id, "topic": t.topic} for t in load_topics()]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    path = args.results or ROOT / "eval" / "results" / f"research_{stamp}.json"
    results = compare(topics, path, max_topics=args.max_topics)
    print(table(results))
    print(f"\nResults: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
