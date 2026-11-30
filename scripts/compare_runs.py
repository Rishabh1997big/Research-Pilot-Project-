"""E7: compare two evaluation runs (usually v1 and v2) metric by metric.

    uv run python scripts/compare_runs.py v1-2026-11-30 v2-2026-11-30            # tables on screen
    uv run python scripts/compare_runs.py v1-2026-11-30 v2-2026-11-30 --markdown docs/eval_comparison.md

Only topics finished in BOTH runs are compared, so a topic one version could not finish never tilts the numbers.
For every metric: the mean of each run over those topics, and the difference (second minus first).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import RUNS_DIR  # noqa: E402
from eval.results import FAMILIES, RunResult, load_run  # noqa: E402


def compare(first: RunResult, second: RunResult) -> dict[str, Any]:
    a = {t.topic_id: t for t in first.topics if t.status == "done"}
    b = {t.topic_id: t for t in second.topics if t.status == "done"}
    shared = sorted(set(a) & set(b))
    families: dict[str, list[dict[str, Any]]] = {}
    for family in FAMILIES:
        names = sorted(
            {n for t in shared for n in getattr(a[t], family)} | {n for t in shared for n in getattr(b[t], family)}
        )
        rows = []
        for name in names:
            va = [v for t in shared if (v := getattr(a[t], family).get(name)) is not None]
            vb = [v for t in shared if (v := getattr(b[t], family).get(name)) is not None]
            ma = round(sum(va) / len(va), 4) if va else None
            mb = round(sum(vb) / len(vb), 4) if vb else None
            diff = round(mb - ma, 4) if ma is not None and mb is not None else None
            per_topic = {t: (getattr(a[t], family).get(name), getattr(b[t], family).get(name)) for t in shared}
            rows.append({"metric": name, "first": ma, "second": mb, "difference": diff, "per_topic": per_topic})
        families[family] = rows
    return {
        "first": first.run_name,
        "second": second.run_name,
        "topics": shared,
        "only_first": sorted(set(a) - set(b)),
        "only_second": sorted(set(b) - set(a)),
        "families": families,
    }


def _cell(value: Any, signed: bool = False) -> str:
    if value is None:
        return "-"
    return f"{value:+.4g}" if signed else f"{value:.4g}"


def markdown(result: dict[str, Any]) -> str:
    lines = [f"Compared on {len(result['topics'])} topics finished in both runs: {', '.join(result['topics'])}.", ""]
    for family, rows in result["families"].items():
        lines += [
            f"### {family.replace('_', ' ')}",
            "",
            f"| metric | {result['first']} | {result['second']} | difference |",
            "| --- | --- | --- | --- |",
        ]
        for r in rows:
            lines.append(
                f"| {r['metric']} | {_cell(r['first'])} | {_cell(r['second'])} | {_cell(r['difference'], True)} |"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument("--markdown", type=Path, help="also write the tables to this Markdown file")
    args = parser.parse_args()
    result = compare(load_run(args.first, RUNS_DIR), load_run(args.second, RUNS_DIR))
    text = markdown(result)
    print(text)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
