"""D8: run the REAL analysis on one saved report and print how it went (needs the AI keys in .env; costs AI calls).

    uv run python scripts/analysis_smoke.py --report 999055e8cfc9                 # a research run id or report id
    uv run python scripts/analysis_smoke.py --report 999055e8cfc9 --max-calls 10
    uv run python scripts/analysis_smoke.py --file eval/fixtures/reports/synthetic-ev-2w.json

The report comes from the chatbot's report registry (delivered reports), or from --file. Read only.
A hard cap on AI calls (--max-calls, default 15) stops the run cleanly. Prints the time, the AI calls, the model and a
short summary. Nothing is saved unless --save is given (then it goes where the app keeps analyses, data/analysis/).
Not part of `uv run pytest`. Never prints keys. Exit code 1 when the AI could not be used at all.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.agents.analysis.context import AnalysisContext  # noqa: E402
from app.agents.analysis.graph import run_analysis  # noqa: E402
from app.agents.analysis.store import AnalysisStore  # noqa: E402

SPEED_TARGET_S = 60
CALL_TARGET = 15


def load(report_id: str | None, file: Path | None) -> dict[str, Any]:
    """Read only: a report file, or a report delivered to the chatbot's report registry (where every report that was
    chatted with or delivered lives). The research runner is not started here: starting it would touch runs."""
    if file is not None:
        data = json.loads(file.read_text(encoding="utf-8"))
        return data.get("report", data)
    from app.chatbot.config import get_settings
    from app.chatbot.kb.registry import ReportRegistry

    registry = ReportRegistry(get_settings().reports_path)
    if report_id and registry.exists(report_id):
        return registry.get(report_id).model_dump()
    raise SystemExit(f"No delivered report with id {report_id!r}; pass the report as --file instead.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", help="a research run id or report id")
    source.add_argument("--file", type=Path, help="a report JSON file")
    parser.add_argument("--max-calls", type=int, default=CALL_TARGET, help="hard cap on AI calls (default 15)")
    parser.add_argument("--save", action="store_true", help="save the analysis where the app keeps analyses")
    args = parser.parse_args()

    report = load(args.report, args.file)
    ctx = AnalysisContext(max_requests=max(args.max_calls, 1))
    started = time.perf_counter()
    analysis = run_analysis(report, ctx=ctx)
    seconds = time.perf_counter() - started

    titles = {s["section_id"]: s.get("title", "") for s in report.get("sections", [])}
    print(f"Report      {analysis.report_id}  {report.get('title', '')[:70]}")
    print(f"Model       {analysis.model}")
    print(f"Time        {seconds:.1f} s   (target under {SPEED_TARGET_S} s)")
    print(f"AI calls    {ctx.requests} (cap {args.max_calls}; usable answers {ctx.answered})")
    print(f"Overall     {analysis.overall.label} ({analysis.overall.confidence:.2f}): {analysis.overall.justification}")
    for s in analysis.sections:
        print(f"  {s.section_id:4} {s.label:12} {titles.get(s.section_id, '')[:60]}")
    print(f"Sources     {dict(Counter(s.label for s in analysis.sources))}")
    print(f"Recommend.  {dict(Counter(r.kind for r in analysis.recommendations))}")
    for r in analysis.recommendations[:4]:
        print(f"  - {r.kind}: {r.text[:100]}  sections {r.section_ids} sources {r.source_ids}")
    for w in analysis.warnings:
        print(f"Warning     {w}")
    if args.save:
        AnalysisStore().save(analysis)
        print("Saved.")
    return 1 if ctx.unavailable and ctx.answered == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
