"""C5: the chat scorecard. Joins result files of scripts/eval_report_chat.py and writes docs/CHAT_SCORECARD.md.

    uv run python scripts/chat_scorecard.py --real eval/results/chatbot_A.json eval/results/chatbot_B.json \
        --standin eval/results/chatbot_C.json --model "gemini/gemini-3.1-flash-lite" --calls 612

--real: the files of the real-AI run (a run split over several sessions with --reports gives several files; a report
that appears twice counts from the later file). --standin: one run of the same questions with the free stand-in model,
shown next to the real numbers. Scores overall, per report and per question type: refusal recall, wrong refusals,
retrieval hit rate, facts reaching the AI, facts in the answer, citations (answers that cite an excerpt, and whose
citations all point to an excerpt the AI was given), latency p50 / p95. Every question that went wrong is listed,
grouped by reason. No AI, no network.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.chatbot_runner import Outcome, summarize  # noqa: E402

CITE = re.compile(r"\[E?(\d{1,3})\]")
METRICS = (
    ("refusal_recall", "refused when it should"),
    ("wrong_refusal_rate", "refused wrongly"),
    ("retrieval_hit_rate", "right section found"),
    ("fact_recall_context", "facts reached the AI"),
    ("fact_match_answer", "facts in the answer"),
    ("citing", "answers citing the report"),
    ("citations_valid", "citations point to given excerpts"),
)


def load(paths: list[Path]) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Outcomes per report (a later file replaces an earlier one's report) and each file's run settings."""
    reports: dict[str, list[dict[str, Any]]] = {}
    runs = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        runs.append(data.get("run", {}))
        for report_id, result in data.get("reports", {}).items():
            reports[report_id] = result["outcomes"]
    return reports, runs


def citation_rates(outcomes: list[dict[str, Any]]) -> dict[str, float | None]:
    """Of the answered questions (not refused, no error, not a greeting): the share that cite at least one excerpt,
    and of those, the share whose every citation number points to an excerpt the AI was given."""
    answered = [o for o in outcomes if not o["error"] and not o["refused"] and not o.get("expect_no_search")]
    citing = [o for o in answered if CITE.search(o["answer"] or "")]
    valid = [o for o in citing if set(map(int, CITE.findall(o["answer"]))) <= _allowed(o)]
    return {
        "citing": round(len(citing) / len(answered), 4) if answered else None,
        "citations_valid": round(len(valid) / len(citing), 4) if citing else None,
    }


def _allowed(o: dict[str, Any]) -> set[int]:
    """Citation numbers that point to something the AI was given: excerpt positions (E1..En) and report numbers."""
    sources = o.get("sources") or []
    return set(range(1, len(sources) + 1)) | {int(s["number"]) for s in sources if s.get("number")}


def score(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    result = summarize([Outcome(**o) for o in outcomes])
    return result | citation_rates(outcomes)


def problem(o: dict[str, Any]) -> str | None:
    """Why a question went wrong with the real model (None when it went as expected)."""
    if o["error"]:
        return f"error ({o['error']})"
    if o["refused"] and not o["must_refuse"]:
        return "refused a question the report answers"
    if o["must_refuse"] and not o["refused"]:
        return "answered a question it should have refused"
    if o["hit"] is False:
        return "the right section was not found"
    if o["facts_in_context"] is False:
        return "the facts did not reach the AI"
    if o["facts_in_answer"] is False:
        return "the facts reached the AI but are not in the answer"
    return None


def scorecard(real: dict[str, list[dict]], standin: dict[str, list[dict]], model: str, calls: str) -> str:
    every = [o for outcomes in real.values() for o in outcomes]
    overall_real = score(every)
    overall_standin = score([o for outcomes in standin.values() for o in outcomes]) if standin else {}
    lines = [
        "# Report chat scorecard (C5)",
        "",
        f"Made {datetime.now(UTC).date()} by `scripts/chat_scorecard.py` from the real-AI run of "
        "`scripts/eval_report_chat.py --real-llm`.",
        "",
        f"- Model: {model}. AI calls: {calls}. Questions: {len(every)} on {len(real)} reports "
        f"({overall_real['errors']} errors).",
        "- Stand-in: the same questions with the free extractive stand-in model (no AI). It cannot judge whether the "
        "report answers a question, so its refusal numbers are low by design; it measures the search, checks and "
        "routing.",
        "",
        "## Overall",
        "",
        "| Measure | Real AI | Stand-in |",
        "| --- | --- | --- |",
    ]
    for key, label in METRICS:
        lines.append(f"| {label} | {_pct(overall_real.get(key))} | {_pct(overall_standin.get(key))} |")
    lat_r, lat_s = overall_real.get("latency_ms") or {}, overall_standin.get("latency_ms") or {}
    lines.append(f"| answer time p50 / p95 | {_ms(lat_r)} | {_ms(lat_s)} |")
    lines += [
        "",
        "## By question type",
        "",
        "| Type | Questions | " + " | ".join(lb for _, lb in METRICS) + " |",
        "| --- | --- | " + " | ".join("---" for _ in METRICS) + " |",
    ]
    for kind in sorted({o["type"] for o in every}):
        group = score([o for o in every if o["type"] == kind])
        lines.append(f"| {kind} | {group['questions']} | " + " | ".join(_pct(group.get(k)) for k, _ in METRICS) + " |")
    lines += [
        "",
        "## By report",
        "",
        "| Report | Questions | " + " | ".join(lb for _, lb in METRICS) + " |",
        "| --- | --- | " + " | ".join("---" for _ in METRICS) + " |",
    ]
    for report_id in sorted(real):
        group = score(real[report_id])
        lines.append(
            f"| {report_id} | {group['questions']} | " + " | ".join(_pct(group.get(k)) for k, _ in METRICS) + " |"
        )
    grouped: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for report_id, outcomes in real.items():
        for o in outcomes:
            if why := problem(o):
                grouped[why].append((report_id, o))
    lines += ["", "## Questions that went wrong", ""]
    if not grouped:
        lines.append("None.")
    for why, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
        lines += [f"### {why} ({len(items)})", ""]
        for report_id, o in items:
            answer = " ".join((o["answer"] or "").split())[:160]
            lines.append(f"- `{report_id}` {o['id']} [{o['type']}] {o['question'][:110]}  \n  Answer: {answer}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _pct(value: Any) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def _ms(latency: dict) -> str:
    return f"{latency['p50']:.0f} / {latency['p95']:.0f} ms" if latency else "-"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--real", type=Path, nargs="+", required=True)
    parser.add_argument("--standin", type=Path)
    parser.add_argument("--model", default="the team AI layer")
    parser.add_argument("--calls", default="not recorded")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "CHAT_SCORECARD.md")
    args = parser.parse_args()
    real, runs = load(args.real)
    if not all(r.get("real_llm") for r in runs):
        raise SystemExit("Every --real file must come from a --real-llm run.")
    standin = load([args.standin])[0] if args.standin else {}
    args.out.write_text(scorecard(real, standin, args.model, args.calls), encoding="utf-8")
    print("Wrote", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
