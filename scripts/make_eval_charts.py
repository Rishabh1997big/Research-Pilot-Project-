"""E10: one bar chart per metric family, version 1 against version 2, as SVG files (no plotting library needed).

    uv run python scripts/make_eval_charts.py v1-2026-11-30 v2-2026-11-30          # writes docs/eval_charts/*.svg

Only topics finished in both runs are used (the same rule as scripts/compare_runs.py). Each chart shows the mean of
each metric for both versions, with the value written on every bar, a title, axis labels and a legend. Metrics on a
0 to 1 scale share one chart per family; counts and times (other scales) are left to the tables.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import RUNS_DIR  # noqa: E402
from eval.results import load_run  # noqa: E402

OUT = ROOT / "docs" / "eval_charts"
COLOURS = ("#5B6672", "#C2410C")  # slate for v1, deep ember for v2: both 4.5:1 or more on white
TITLES = {"report_metrics": "Report quality", "chatbot_metrics": "Chat quality"}
LOWER_IS_BETTER = {"hallucination_rate", "wrong_refusal_rate", "max_domain_share"}


def _compare_module():
    spec = importlib.util.spec_from_file_location("compare_runs", ROOT / "scripts" / "compare_runs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bar_chart(title: str, rows: list[tuple[str, float | None, float | None]], names: tuple[str, str]) -> str:
    """A grouped horizontal bar chart (0 to 1) as SVG text."""
    left, bar, gap, width = 230, 16, 18, 360
    height = 70 + len(rows) * (2 * bar + gap) + 30
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{left + width + 80}" height="{height}" '
        f'font-family="Helvetica, Arial, sans-serif" font-size="13" role="img" aria-label="{escape(title)}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="16" y="28" font-size="17" font-weight="600" fill="#14181F">{escape(title)}</text>',
    ]
    for i, name in enumerate(names):
        x = left + i * 140
        parts.append(f'<rect x="{x}" y="40" width="12" height="12" fill="{COLOURS[i]}"/>')
        parts.append(f'<text x="{x + 18}" y="51" fill="#14181F">{escape(name)}</text>')
    y = 70
    for label, first, second in rows:
        better = " (lower is better)" if label in LOWER_IS_BETTER else ""
        parts.append(f'<text x="{left - 10}" y="{y + bar + 4}" text-anchor="end" fill="#14181F">'
                     f"{escape(label.replace('_', ' ') + better)}</text>")  # fmt: skip
        for j, value in enumerate((first, second)):
            top = y + j * bar
            if value is None:
                parts.append(f'<text x="{left + 4}" y="{top + bar - 4}" fill="#5B6672">no value</text>')
                continue
            length = max(1.0, width * max(0.0, min(1.0, value)))
            parts.append(f'<rect x="{left}" y="{top}" width="{length:.1f}" height="{bar - 2}" fill="{COLOURS[j]}"/>')
            parts.append(f'<text x="{left + length + 6:.1f}" y="{top + bar - 4}" fill="#14181F">{value:.2f}</text>')
        y += 2 * bar + gap
    axis_y = y + 4
    parts.append(f'<line x1="{left}" y1="{axis_y}" x2="{left + width}" y2="{axis_y}" stroke="#5B6672"/>')
    for tick in (0, 0.25, 0.5, 0.75, 1):
        x = left + width * tick
        parts.append(f'<text x="{x:.1f}" y="{axis_y + 16}" text-anchor="middle" fill="#5B6672">{tick:g}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def charts(first_name: str, second_name: str, directory: Path = RUNS_DIR, out: Path = OUT) -> list[Path]:
    result = _compare_module().compare(load_run(first_name, directory), load_run(second_name, directory))
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for family, title in TITLES.items():
        rows = [
            (r["metric"], r["first"], r["second"])
            for r in result["families"].get(family, [])
            if all(v is None or 0 <= v <= 1 for v in (r["first"], r["second"]))
            and (r["first"] is not None or r["second"] is not None)
        ]
        if not rows:
            continue
        chart_title = f"{title}: {first_name} vs {second_name} ({len(result['topics'])} topics)"
        path = out / f"{family}.svg"
        path.write_text(bar_chart(chart_title, rows, (first_name, second_name)), encoding="utf-8")
        written.append(path)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("first")
    parser.add_argument("second")
    args = parser.parse_args()
    for path in charts(args.first, args.second):
        print("Wrote", path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
