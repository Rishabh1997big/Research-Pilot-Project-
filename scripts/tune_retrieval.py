"""Sweep the retrieval settings one at a time and print a table (RAGBOT_TASKS.md T17, the part that needs no AI key).

    uv run python scripts/tune_retrieval.py                    # every sweep, stand-in model (free, a few minutes)
    uv run python scripts/tune_retrieval.py --only RERANK_MIN_SCORE
    uv run python scripts/tune_retrieval.py --real-llm --max-calls 120   # same sweeps with the real model (needs .env)

Each setting change runs scripts/eval_report_chat.py in its own process (so the setting really applies) on all the
question files. One change at a time: every row differs from the baseline in exactly one setting.
With the stand-in model, `refusal_recall` only counts refusals decided before the model (no excerpt above the relevance
floor, input checks), `wrong_refusal` is the price of a higher floor, and `hit` / `facts_ctx` show whether the right
excerpts still reach the model. The final pick needs a run with `--real-llm`.
The table is printed and saved to eval/results/tuning_<time>.md.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SWEEPS: dict[str, list[str]] = {
    "REPORT_CHUNK_SIZE": ["500", "800", "1200"],
    "REPORT_CHUNK_OVERLAP": ["50", "100", "200"],
    "RERANK_KEEP": ["2", "3", "4", "5"],
    "RERANK_MIN_SCORE": ["0", "0.0005", "0.005", "0.02", "0.05"],
    "HYBRID_SEARCH": ["true", "false"],
    "RERANK_MODEL": ["cross-encoder/ms-marco-MiniLM-L-6-v2", ""],  # "" = reranker off
}
BASELINE = {
    "REPORT_CHUNK_SIZE": "800", "REPORT_CHUNK_OVERLAP": "100", "RERANK_KEEP": "3", "RERANK_MIN_SCORE": "0.0005",
    "HYBRID_SEARCH": "true", "RERANK_MODEL": "cross-encoder/ms-marco-MiniLM-L-6-v2",
}  # fmt: skip


def run_once(overrides: dict[str, str], real_llm: bool, max_calls: int) -> dict | None:
    out = Path(tempfile.mkdtemp(prefix="researchpilot-tune-"))
    cmd = [sys.executable, str(ROOT / "scripts" / "eval_report_chat.py"), "--out", str(out)]
    if real_llm:
        cmd += ["--real-llm", "--max-calls", str(max_calls)]
    env = {**os.environ, **BASELINE, **overrides, "CHATBOT_WARMUP": "false"}
    done = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=ROOT, check=False)
    files = sorted(out.glob("chatbot_*.json"))
    if not files:
        print(f"  (run failed: exit {done.returncode}; last output: {done.stdout[-300:]!r})", file=sys.stderr)
        return None
    return json.loads(files[-1].read_text(encoding="utf-8"))["overall"]  # type: ignore[no-any-return]


def cell(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="one setting name, e.g. RERANK_MIN_SCORE")
    parser.add_argument("--real-llm", action="store_true")
    parser.add_argument("--max-calls", type=int, default=120, help="per run, when --real-llm")
    args = parser.parse_args(argv)
    sweeps = {k: v for k, v in SWEEPS.items() if not args.only or k == args.only}
    if not sweeps:
        print(f"Unknown setting {args.only!r}. Choose from: {', '.join(SWEEPS)}")
        return 1

    mode = "real model" if args.real_llm else "stand-in model"
    lines = [
        f"Retrieval sweep ({mode}), {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "| setting | value | refusal_recall | wrong_refusal | hit | facts_ctx | facts_ans | p50 ms | p95 ms | errors |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, values in sweeps.items():
        for value in values:
            print(f"{name}={value or '(empty)'} ...", flush=True)
            overall = run_once({name: value}, args.real_llm, args.max_calls)
            mark = " (baseline)" if BASELINE[name] == value else ""
            if overall is None:
                lines.append(f"| {name} | {value or 'off'}{mark} | failed | | | | | | | |")
                continue
            lat = overall["latency_ms"] or {}
            lines.append(
                f"| {name} | {value or 'off'}{mark} | {cell(overall['refusal_recall'])} | "
                f"{cell(overall['wrong_refusal_rate'])} | {cell(overall['retrieval_hit_rate'])} | "
                f"{cell(overall['fact_recall_context'])} | {cell(overall['fact_match_answer'])} | "
                f"{lat.get('p50', '-')} | {lat.get('p95', '-')} | {overall['errors']} |"
            )
    table = "\n".join(lines)
    print("\n" + table)
    results = ROOT / "eval" / "results"
    results.mkdir(parents=True, exist_ok=True)
    path = results / f"tuning_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.md"
    path.write_text(table + "\n", encoding="utf-8")
    print("\nSaved:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
