"""Estimated cost of the research in evaluation runs, from their token counts and the price table (no AI calls).

    uv run python scripts/estimate_cost.py v1-final v2-final              # a table on screen
    uv run python scripts/estimate_cost.py v1-final v2-final --markdown docs/eval_cost.md

The runs record input and output tokens per topic but not which provider answered each call (the main AI or the spare),
so the cost is given as a range: every token at the cheapest model in eval/prices.json, up to every token at the
dearest. The prices are paid list prices; the project itself ran on free tiers, so what it really paid was 0.
Only the research is counted (the judge and the chat questions are evaluation overhead, not the product's cost), and
only topics finished in every run given, like scripts/compare_runs.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PRICES = ROOT / "eval" / "prices.json"
RUNS = ROOT / "eval" / "results" / "runs"


def cost(input_tokens: float, output_tokens: float, model: dict) -> float:
    """US dollars for these tokens at one model's prices (per million tokens)."""
    return (input_tokens * model["input_per_million"] + output_tokens * model["output_per_million"]) / 1_000_000


def estimate(runs: dict[str, list[dict]], prices: dict) -> dict:
    """Per run: mean tokens per report and the cost range per report and per 100 reports."""
    finished = [{t["topic_id"] for t in topics if t.get("status") == "done"} for topics in runs.values()]
    both = sorted(set.intersection(*finished)) if finished else []
    models = prices["models"]
    out = {"topics": both, "runs": {}}
    for name, topics in runs.items():
        rows = [t["system_metrics"] for t in topics if t["topic_id"] in both]
        rows = [r for r in rows if r.get("input_tokens") is not None and r.get("output_tokens") is not None]
        if not rows:
            out["runs"][name] = None
            continue
        tin = sum(r["input_tokens"] for r in rows) / len(rows)
        tout = sum(r["output_tokens"] for r in rows) / len(rows)
        per_model = {m: cost(tin, tout, p) for m, p in models.items()}
        out["runs"][name] = {"input_tokens": tin, "output_tokens": tout, "per_model": per_model,
                             "low": min(per_model.values()), "high": max(per_model.values())}
    return out


def markdown(result: dict, prices: dict) -> str:
    names = list(result["runs"])
    lines = ["# Estimated research cost", "",
             f"Written by `scripts/estimate_cost.py {' '.join(names)}` from the run files and `eval/prices.json` "
             f"(paid list prices checked on {prices['checked_on']}). Mean over the {len(result['topics'])} topics "
             f"finished in every run: {', '.join(result['topics'])}. The project ran on free tiers, so it paid 0.", "",
             "| Run | Input tokens per report | Output tokens per report | "
             + " | ".join(f"Cost per report at {m}" for m in prices["models"]) + " | Per 100 reports |",
             "| --- | --- | --- | " + "--- | " * len(prices["models"]) + "--- |"]
    for name, r in result["runs"].items():
        if r is None:
            lines.append(f"| {name} | not measured | | " + "| " * len(prices["models"]) + "|")
            continue
        lines.append(f"| {name} | {r['input_tokens']:,.0f} | {r['output_tokens']:,.0f} | "
                     + " | ".join(f"${v:.4f}" for v in r["per_model"].values())
                     + f" | ${r['low'] * 100:.2f} to ${r['high'] * 100:.2f} |")
    lines += ["", "The runs do not record which provider answered each call, so the true cost lies between the two "
              "model columns. Only the research is counted, not the evaluation's judge or chat calls."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("runs", nargs="+", help="run names in eval/results/runs/")
    parser.add_argument("--markdown", type=Path, help="also write the table to this Markdown file")
    args = parser.parse_args(argv)
    prices = json.loads(PRICES.read_text(encoding="utf-8"))
    runs = {}
    for name in args.runs:
        path = RUNS / f"{name}.json"
        if not path.exists():
            print(f"No run file {path.relative_to(ROOT)}")
            return 1
        runs[name] = json.loads(path.read_text(encoding="utf-8"))["topics"]
    text = markdown(estimate(runs, prices), prices)
    print(text)
    if args.markdown:
        args.markdown.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
