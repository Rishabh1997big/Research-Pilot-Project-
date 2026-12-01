"""E10: fill the evaluation report's tables and quoted numbers from the two run files (no number is typed by hand).

    uv run python scripts/make_eval_report.py v1-dec v2-dec

Reads docs/EVALUATION_REPORT.template.md and writes docs/EVALUATION_REPORT.md, replacing:
    {{TABLE:<family>}}           the overall table of a metric family (eval/report_tables.py)
    {{KIND:<family>}}            the same table per topic kind
    {{V1:<group>.<metric>}}      the v1 value (mean over the topics both runs finished), likewise {{V2:...}}
    {{DIFF:<group>.<metric>}}    v2 - v1;  {{PCT:<group>.<metric>}}  the change in percent of v1
    {{TOPICS}}                   the number of topics both runs finished
tests/test_eval_report_tables.py then checks every table row of the written report against the run files.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import RESULTS_DIR  # noqa: E402
from eval.report_tables import common_topics, family_table, fmt, fmt_diff, kind_table, overall  # noqa: E402
from eval.results import load_run  # noqa: E402

TEMPLATE = ROOT / "docs" / "EVALUATION_REPORT.template.md"
OUT = ROOT / "docs" / "EVALUATION_REPORT.md"
TOKEN = re.compile(r"\{\{(TABLE|KIND|V1|V2|DIFF|PCT|TOPICS|COUNT)(?::([\w.\-]+))?\}\}")


def detail_counts(run_name: str, results_dir: Path, topics: list[str]) -> dict[str, int]:
    """Counts over the per-topic detail files of the topics both runs finished: citations by link status and by
    status, claims by status, uncited sentences."""
    counts: dict[str, int] = {}
    for topic in topics:
        d = json.loads((results_dir / run_name / f"{topic}.json").read_text(encoding="utf-8"))
        for c in (d.get("citations") or {}).get("citations", []):
            counts["citations"] = counts.get("citations", 0) + 1
            counts[f"link_{c['link']}"] = counts.get(f"link_{c['link']}", 0) + 1
            counts[f"citation_{c['status']}"] = counts.get(f"citation_{c['status']}", 0) + 1
        g = d.get("grounding") or {}
        for c in g.get("claims", []):
            counts["claims"] = counts.get("claims", 0) + 1
            counts[f"claim_{c['status']}"] = counts.get(f"claim_{c['status']}", 0) + 1
        counts["uncited"] = counts.get("uncited", 0) + (g.get("counts") or {}).get("uncited", 0)
    return counts


def fill(text: str, a, b, kinds: dict[str, str], results_dir: Path = RESULTS_DIR) -> str:
    topics = common_topics(a, b)
    counts = {run.version_tag: detail_counts(run.run_name, results_dir, topics) for run in (a, b)}

    def value(match: re.Match) -> str:
        kind, arg = match.group(1), match.group(2)
        if kind == "COUNT":  # {{COUNT:v1.link_blocked}}
            tag, key = arg.split(".", 1)
            return str(counts[tag].get(key, 0))
        if kind == "TABLE":
            return family_table(a, b, arg)
        if kind == "KIND":
            return kind_table(a, b, arg, kinds)
        if kind == "TOPICS":
            return str(len(common_topics(a, b)))
        group, metric = arg.split(".", 1)
        va, vb = overall(a, b, group, metric)
        if kind == "V1":
            return fmt(va)
        if kind == "V2":
            return fmt(vb)
        if kind == "DIFF":
            return fmt_diff(va, vb)
        if va in (None, 0) or vb is None:
            return "-"
        pct = round(100 * (vb - va) / abs(va))
        return f"{'+' if pct > 0 else ''}{pct}%"

    return TOKEN.sub(value, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("first")
    parser.add_argument("second")
    parser.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args(argv)
    kinds = json.loads((ROOT / "eval" / "topic_kinds.json").read_text(encoding="utf-8"))
    a, b = load_run(args.first, args.results_dir), load_run(args.second, args.results_dir)
    OUT.write_text(fill(TEMPLATE.read_text(encoding="utf-8"), a, b, kinds, args.results_dir), encoding="utf-8")
    left = TOKEN.findall(OUT.read_text(encoding="utf-8"))
    print(f"wrote {OUT}" + (f"; unfilled tokens: {left}" if left else ""))
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
