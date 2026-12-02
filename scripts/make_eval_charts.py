"""E10: one bar chart per metric family, v1 against v2, from the two run files (PNG in docs/eval_charts/).

    uv run --group eval python scripts/make_eval_charts.py v1-dec v2-dec

Needs matplotlib (optional "eval" group). The values are the same as the report's tables (eval/report_tables.py):
the mean over the topics both runs finished. Plain colours that print well (grey and dark blue), a title, axis labels
and the numbers on the bars; a missing value is shown as "n/a" with no bar.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import RESULTS_DIR  # noqa: E402
from eval.report_tables import FAMILIES, chart_values, common_topics, fmt  # noqa: E402
from eval.results import load_run  # noqa: E402

OUT_DIR = ROOT / "docs" / "eval_charts"
COLOURS = ("#9a9a9a", "#1f3b73")  # v1 grey, v2 dark blue: distinct in colour and in black-and-white print


def draw(family: str, values: list[tuple[str, float | None, float | None]], tags: tuple[str, str], topics: int,
         out: Path) -> Path:  # fmt: skip
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    title = FAMILIES[family][0]
    # One small panel per metric, each with its own y scale: metrics of one family can differ by orders of magnitude
    # (seconds, AI calls, milliseconds), and on a shared axis the small ones would vanish.
    fig, axes = plt.subplots(1, len(values), figsize=(max(6.0, 2.2 * len(values) + 1), 4.2), dpi=150, squeeze=False)
    for ax, row in zip(axes[0], values, strict=True):
        for index, tag in enumerate(tags):
            value = row[1 + index]
            if value is None:
                ax.text(index, 0, "n/a", ha="center", va="bottom", fontsize=8)
                continue
            bar = ax.bar(index, value, 0.7, color=COLOURS[index], edgecolor="black", linewidth=0.5, label=tag)
            ax.bar_label(bar, labels=[fmt(value)], padding=2, fontsize=8)
        ax.set_xticks([0, 1], list(tags), fontsize=8)
        ax.set_xlim(-0.7, 1.7)
        ax.set_title(row[0], fontsize=8, wrap=True)
        ax.tick_params(axis="y", labelsize=7)
        ax.spines[["top", "right"]].set_visible(False)
        ax.margins(y=0.15)
    axes[0][0].set_ylabel("Mean over topics")
    fig.suptitle(f"{title}: {tags[0]} vs {tags[1]} ({topics} topics finished in both runs)", fontsize=10)
    fig.tight_layout()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{family}.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR)
    args = parser.parse_args(argv)
    a, b = load_run(args.first, args.results_dir), load_run(args.second, args.results_dir)
    topics = len(common_topics(a, b))
    for family in FAMILIES:
        path = draw(family, chart_values(a, b, family), (a.version_tag, b.version_tag), topics, args.out)
        print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
