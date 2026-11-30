"""RA19: one real topic end to end against the real LLM, search and web, with hard caps. Never run in CI.

    uv run python scripts/research_smoke.py --topic "Electric two-wheelers in India" --auto-approve
    uv run python scripts/research_smoke.py --no-verify --max-llm-calls 30 --max-fetches 20 --auto-approve

Prints the outline, each section (first 200 characters), the sources, warnings and metrics. Exits with 1 when the
report breaks the contract (validate_report_json) or cites a URL that was not read in this run. The page cache is off
unless --use-cache is given, so every cited page is fetched (and checked) in this run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capped live smoke run of the research agent")
    parser.add_argument("--topic", default="Electric two-wheelers in India")
    parser.add_argument("--max-llm-calls", type=int, default=40)
    parser.add_argument("--max-fetches", type=int, default=25)
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--auto-approve", action="store_true", help="approve the outline without asking")
    parser.add_argument("--use-cache", action="store_true", help="read pages and searches from the disk cache")
    args = parser.parse_args(argv)

    from app.agents.research.config import ResearchConfig
    from app.agents.research.evaluate import estimate_cost, load_price_table, run_research_sync
    from app.agents.research.export import validate_report_json
    from app.agents.research.schemas import PageResult
    from app.tools.reader import HttpFetcher
    from app.tools.search import canonical_url

    config = ResearchConfig.from_env().with_overrides(
        max_llm_calls=args.max_llm_calls,
        max_total_fetches=args.max_fetches,
        verify_enabled=args.verify,
        version_tag="smoke",
        cache_mode="readwrite" if args.use_cache else "off",
    )

    read_ok: set[str] = set()

    class RecordingFetcher(HttpFetcher):
        def fetch(self, url: str) -> PageResult:
            page = super().fetch(url)
            if page.status == "ok":
                read_ok.add(canonical_url(page.final_url))
            return page

    result = run_research_sync(args.topic, approve_outline=args.auto_approve, config=config,
                               fetcher=RecordingFetcher(config))  # fmt: skip
    report = result.report_json
    print(f"Run {result.run_id}: {result.status}")
    if report is None:
        print("No report (the outline is waiting for approval, or the run ended early).")
        print("Warnings:", result.warnings)
        return 0 if not args.auto_approve else 1

    print(f"\nTitle: {report['title']}\n\nOutline and sections:")
    for section in report["sections"]:
        text = section["text"].replace("\n", " ")
        print(f"  {section['index']}. {section['title']} [{section['status']}]\n     {text[:200]}")
    print("\nSources:")
    for source in report["sources"]:
        print(f"  [{source['id']}] {source['status']:<10} {source['url']}")
    for removed in report.get("removed_sources", []):
        print(f"  removed: {removed['url']} ({removed['reason']})")
    print("\nWarnings:", json.dumps(report["warnings"], indent=2))
    print("Verification:", json.dumps(report["verification"]))
    print("Metrics:", json.dumps({k: v for k, v in result.state_metrics.items() if not k.startswith("section_")}))
    cost = estimate_cost(result.state_metrics, load_price_table())
    print("Estimated cost:", "unknown (no RA_PRICE_TABLE)" if cost is None else cost)

    problems = validate_report_json(report)
    missing = [s["url"] for s in report["sources"] if not args.use_cache and canonical_url(s["url"]) not in read_ok]
    if problems or missing:
        print("\nFAILED:", problems, "cited but not read in this run:", missing)
        return 1
    print("\nOK: the report passes the contract and every cited URL was read in this run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
