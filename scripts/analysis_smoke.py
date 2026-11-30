"""D8: run the REAL analysis (real AI calls) on one report and print how it went. Not part of `uv run pytest`.

    uv run python scripts/analysis_smoke.py --report <report_id>            # a report saved in the app (ReportRegistry)
    uv run python scripts/analysis_smoke.py --file eval/fixtures/real_reports/666e0edbbee4.json
    uv run python scripts/analysis_smoke.py --list                          # the saved reports
    options: --max-calls N (hard cap on AI calls, default 15), --save (store the result like the app does)

Prints the time taken, the number of AI calls, the models that answered and a short summary. The AI keys come from
.env through the team settings; they are never read or printed here. Speed target: a normal report finishes in under
60 seconds with at most 15 AI calls (exit code 1 when a run misses it).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.analysis.graph import run_analysis  # noqa: E402
from app.agents.analysis.input import load_report  # noqa: E402
from app.agents.analysis.llm import CallInfo  # noqa: E402
from app.agents.analysis.store import default_store  # noqa: E402
from app.chatbot.config import get_settings  # noqa: E402
from app.chatbot.kb.registry import ReportNotFoundError, ReportRegistry  # noqa: E402

TARGET_SECONDS = 60.0
TARGET_CALLS = 15


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the real analysis on one report.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", help="id of a report saved in the app")
    source.add_argument("--file", type=Path, help="a report JSON file (the frozen report format)")
    source.add_argument("--list", action="store_true", help="list the saved reports and stop")
    parser.add_argument("--max-calls", type=int, default=TARGET_CALLS, help="hard cap on AI calls (default 15)")
    parser.add_argument("--save", action="store_true", help="save the analysis where the app keeps analyses")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    registry = ReportRegistry(get_settings().reports_path)
    if args.list:
        for summary in registry.list():
            print(f"{summary.report_id}  {summary.section_count} sections  {summary.title}")
        return 0
    try:
        if args.file:
            report = load_report(json.loads(args.file.read_text(encoding="utf-8")))
        else:
            report = registry.get(args.report)
    except (OSError, ValueError, ReportNotFoundError) as exc:
        print(f"Could not read the report: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    info = CallInfo(max_calls=max(args.max_calls, 0))
    started = time.monotonic()
    analysis = run_analysis(report, info=info)
    seconds = time.monotonic() - started
    if args.save:
        default_store().save(analysis)

    print(f"Report:      {report.report_id}  {report.title}")
    print(f"Sections:    {len(report.sections)}   sources: {len(report.sources)}")
    print(f"Time:        {seconds:.1f} s")
    print(f"AI calls:    {info.calls} (cap {info.max_calls})")
    print(f"Models:      {analysis.model}")
    print(
        f"Overall:     {analysis.overall.label} ({analysis.overall.confidence:.2f}): {analysis.overall.justification}"
    )
    for section in analysis.sections:
        print(f"  {section.section_id:<4} {section.label:<12} {section.justification}")
    source_labels = Counter(s.label for s in analysis.sources)
    print("Sources:     " + ", ".join(f"{count} {label}" for label, count in source_labels.most_common()))
    kinds = Counter(r.kind for r in analysis.recommendations)
    print("Recommend.:  " + (", ".join(f"{count} {kind}" for kind, count in kinds.items()) or "none"))
    for item in analysis.recommendations[:4]:
        print(f"  - [{item.kind}] {item.text}  (sections {', '.join(item.section_ids)}; sources {item.source_ids})")
    print("Warnings:    " + ("; ".join(analysis.warnings) or "none"))
    on_target = seconds < TARGET_SECONDS and info.calls <= TARGET_CALLS
    print(
        f"Target:      {'met' if on_target else 'MISSED'} "
        f"(under {TARGET_SECONDS:.0f} s and at most {TARGET_CALLS} calls)"
    )
    return 0 if on_target else 1


if __name__ == "__main__":
    raise SystemExit(main())
