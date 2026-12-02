"""E7: compare two evaluation runs (eval/results/<name>.json): v1, v2 and the difference, per metric.

    uv run python scripts/compare_runs.py v1-dec v2-dec                    # tables on screen
    uv run python scripts/compare_runs.py v1-dec v2-dec --out eval/results/compare_v1_v2.md

One table per metric family (report, chat, system): every metric overall (the mean over the topics BOTH runs finished,
so the two columns compare the same topics), then per topic. A dash is a missing value (null, or the topic was not
done in that run); the difference is v2 - v1 and is shown only when both have a value.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import RESULTS_DIR  # noqa: E402
from eval.results import RunResult, load_run  # noqa: E402

GROUPS = (("report_metrics", "Report metrics"), ("chatbot_metrics", "Chat metrics"), ("system_metrics", "System"))


def fmt(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.0f}" if abs(value) >= 100 else f"{value:.3f}".rstrip("0").rstrip(".") or "0"


def diff(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return "-"
    d = b - a
    return ("+" if d > 0 else "") + fmt(d) if d else "0"


def common_done(a: RunResult, b: RunResult) -> list[str]:
    done_b = {t.topic_id for t in b.topics if t.status == "done"}
    return [t.topic_id for t in a.topics if t.status == "done" and t.topic_id in done_b]


def mean(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return sum(present) / len(present) if present else None


def compare(a: RunResult, b: RunResult) -> str:
    topics = common_done(a, b)
    by_a = {t.topic_id: t for t in a.topics}
    by_b = {t.topic_id: t for t in b.topics}
    lines = [f"# {a.run_name} ({a.version_tag}) vs {b.run_name} ({b.version_tag})", "",
             f"Topics finished in both runs: {len(topics)} ({', '.join(topics) or 'none'}). Overall values are the "
             "mean over these topics.", ""]  # fmt: skip
    for group, title in GROUPS:
        names = sorted({n for tid in topics for t in (by_a[tid], by_b[tid]) for n in getattr(t, group)})
        if not names:
            continue
        lines += [f"## {title}", "", f"| Metric | {a.version_tag} | {b.version_tag} | Difference |",
                  "|---|---|---|---|"]  # fmt: skip
        for name in names:
            va = mean([getattr(by_a[tid], group).get(name) for tid in topics])
            vb = mean([getattr(by_b[tid], group).get(name) for tid in topics])
            lines.append(f"| {name} | {fmt(va)} | {fmt(vb)} | {diff(va, vb)} |")
        lines.append("")
        for tid in topics:
            lines += [f"### {title}: {tid} ({by_a[tid].topic})", "",
                      f"| Metric | {a.version_tag} | {b.version_tag} | Difference |", "|---|---|---|---|"]  # fmt: skip
            for name in names:
                va, vb = getattr(by_a[tid], group).get(name), getattr(by_b[tid], group).get(name)
                lines.append(f"| {name} | {fmt(va)} | {fmt(vb)} | {diff(va, vb)} |")
            lines.append("")
    only = sorted({t.topic_id for t in a.topics + b.topics} - set(topics))
    if only:
        lines += ["## Not compared", "", "Topics not finished in both runs: " + ", ".join(only), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("first", help="run name of the first run (usually v1)")
    parser.add_argument("second", help="run name of the second run (usually v2)")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--out", type=Path, help="also write the tables to this Markdown file")
    args = parser.parse_args(argv)
    text = compare(load_run(args.first, args.results_dir), load_run(args.second, args.results_dir))
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
