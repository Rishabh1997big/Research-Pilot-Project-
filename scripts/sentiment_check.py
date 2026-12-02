"""E11: check the analysis agent's sentiment labels and recommendations against careful people.

    uv run python scripts/sentiment_check.py sheet                       # labelling sheet + booklet (no AI)
    uv run python scripts/sentiment_check.py run --name run1             # the analysis on the 30 frozen reports (AI)
    uv run python scripts/sentiment_check.py run --name run2             # a second run, for stability (AI)
    uv run python scripts/sentiment_check.py judge-recs --name run1      # judge every recommendation (AI, cached)
    uv run python scripts/sentiment_check.py pick-recs --name run1       # 20 judge decisions for a person to check
    uv run python scripts/sentiment_check.py report --runs run1 run2     # eval/sentiment_check.md (no AI)

Exit code 2: the AI was unavailable or a call cap was reached; run the same command again later (finished work is
kept). The method and file formats are described in eval/sentiment_eval.py.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from eval import sentiment_eval as se

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sheet", help="write eval/sentiment_labels.json (labels kept) and eval/sentiment_booklet.md")
    run = sub.add_parser("run", help="analyse the frozen reports not yet saved in this run")
    run.add_argument("--name", required=True)
    run.add_argument("--topics", default="", help="comma-separated topic ids (default: all)")
    run.add_argument("--max-calls", type=int, default=300)
    judge = sub.add_parser("judge-recs", help="judge every recommendation of a run")
    judge.add_argument("--name", required=True)
    judge.add_argument("--max-judge-calls", type=int, default=200)
    pick = sub.add_parser("pick-recs", help="copy judged recommendations into the sheet for a person to check")
    pick.add_argument("--name", required=True)
    pick.add_argument("--sample", type=int, default=20)
    pick.add_argument("--seed", type=int, default=7)
    report = sub.add_parser("report", help="write eval/sentiment_check.md")
    report.add_argument("--runs", nargs="*", default=["run1", "run2"])
    args = parser.parse_args(argv)

    if args.command == "sheet":
        counts = se.write_sheet()
        se.BOOKLET.write_text(se.booklet(), encoding="utf-8")
        print(f"{se.SHEET.relative_to(ROOT)}: {counts['items']} items; {se.BOOKLET.relative_to(ROOT)} written")
        return 0
    if args.command == "run":
        topics = [t.strip() for t in args.topics.split(",") if t.strip()] or None
        try:
            counts = se.run_analysis_on_topics(args.name, topics, max_calls=args.max_calls)
        except se.RunStopped as stop:
            print(f"Stopped: {stop}. Run the same command again later.")
            return 2
        done, skipped, calls = counts["done"], counts["skipped"], counts["calls"]
        print(f"Run {args.name}: {done} analysed now, {skipped} already saved, {calls} calls")
        return 0
    if args.command == "judge-recs":
        from eval.judge import Judge, JudgeStop

        j = Judge(max_calls=args.max_judge_calls)
        try:
            results = se.judge_recommendations(args.name, j)
        except JudgeStop:
            return 2
        finally:
            print(f"Judge: {j.stats.calls} AI calls, {j.stats.cache_hits} cache hits")
        print(f"{len(results)} recommendations judged")
        return 0
    if args.command == "pick-recs":
        n = se.pick_recommendation_checks(args.name, args.sample, args.seed)
        print(f"{n} recommendation checks in {se.SHEET.relative_to(ROOT)}")
        return 0
    runs = [name for name in args.runs if (se.RUNS / name).exists()]
    result = se.scores(se.load_sheet(), runs)
    se.REPORT.write_text(se.markdown(result, runs), encoding="utf-8")
    print(f"{se.REPORT.relative_to(ROOT)} written (runs: {', '.join(runs) or 'none'}; {result['gold']} gold labels)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
