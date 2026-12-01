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
    labels = [v[0] for v in values]
    fig, ax = plt.subplots(figsize=(max(6.0, 1.6 * len(labels) + 2), 4.2), dpi=150)
    width = 0.38
    for offset, (index, tag) in zip((-width / 2, width / 2), enumerate(tags), strict=True):
        for i, row in enumerate(values):
            value = row[1 + index]
            x = i + offset
            if value is None:
                ax.text(x, 0, "n/a", ha="center", va="bottom", fontsize=8)
                continue
            bar = ax.bar(x, value, width, color=COLOURS[index], edgecolor="black", linewidth=0.5,
                         label=tag if i == 0 else None)  # fmt: skip
            ax.bar_label(bar, labels=[fmt(value)], padding=2, fontsize=8)
    ax.set_xticks(range(len(labels)), labels, rotation=15 if len(labels) > 3 else 0, ha="right" if len(labels) > 3
                  else "center", fontsize=8)  # fmt: skip
    ax.set_ylabel("Mean over topics")
    ax.set_xlabel(f"Metric ({topics} topics finished in both runs)")
    ax.set_title(f"{title}: {tags[0]} vs {tags[1]}")
    ax.legend(frameon=False)
    ax.spines[["top", "right"]].set_visible(False)
    ax.margins(y=0.15)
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
