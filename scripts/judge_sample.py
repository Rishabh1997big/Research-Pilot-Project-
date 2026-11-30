"""E8 (B6): check the judge by hand. Picks judge decisions from the judge's cache, a person checks each one.

    uv run python scripts/judge_sample.py pick --sample 20 --seed 7      # writes eval/judge_check.json (new round)
    uv run python scripts/judge_sample.py report                         # writes eval/judge_check.md with agreement

A decision is one judged item: a sentence's support by its cited page (citation, E3; the hallucination rate, E4, is
built from the same verdicts), one aspect's coverage (E5), or one structure criterion (E5). Only answers of a real
model are picked (never the stand-in), spread over the kinds (half citations, a quarter each of coverage and structure),
at random with a fixed seed, so the same seed gives the same sample.

In eval/judge_check.json every decision has the input the judge saw (shortened for reading), the judge's answer and
reason, and three answers to fill: "claude" (a first reading), "person" (a team member's, which decides) and their
reasons. Agreement = decisions where the final answer (the person's; Claude's while the person's is missing, marked
provisional) equals the judge's, overall and per kind. Under 80%: change that prompt in eval/prompts.py, raise its
version, rerun that metric, and pick a new round (rounds are kept).
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.config import JUDGE_CACHE  # noqa: E402

CHECK_JSON = ROOT / "eval" / "judge_check.json"
CHECK_MD = ROOT / "eval" / "judge_check.md"
SHARES = {"citation": 0.5, "coverage": 0.25, "structure": 0.25}
WINDOW = 700
THRESHOLD = 0.8


def decisions(cache_dir: Path = JUDGE_CACHE) -> list[dict[str, Any]]:
    """Every checkable decision in the judge's cache (real models only), in a stable order."""
    found: list[dict[str, Any]] = []
    for path in sorted(cache_dir.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8")).get("value") or {}
        except (OSError, ValueError):
            continue
        model, prompt, answer = str(entry.get("model", "")), str(entry.get("prompt", "")), entry.get("answer") or {}
        if not prompt or model in ("", "stand-in", "fake/judge"):
            continue
        kind, version = entry.get("kind"), entry.get("version", "")
        base = {"kind": kind, "version": version, "model": model, "cache": path.stem[:12]}
        if kind == "citation":
            page = _between(prompt, "<<<", ">>>")
            title = _between(prompt, 'Page "', '"')
            sentences = dict(re.findall(r"^(\d+)\. (.+)$", prompt.split("Sentences:\n", 1)[-1], flags=re.M))
            for item in answer.get("verdicts", []):
                sentence = sentences.get(str(item.get("n")), "")
                found.append(
                    base
                    | {
                        "item": f"{title} #{item.get('n')}",
                        "question": f"Does the page support: {sentence}",
                        "input": _window(page, sentence),
                        "judge": item.get("verdict"),
                        "judge_reason": item.get("reason", ""),
                    }
                )
        elif kind == "coverage":
            report = prompt.split("Report:\n", 1)[-1]
            for item in answer.get("aspects", []):
                aspect = str(item.get("aspect", ""))
                found.append(
                    base
                    | {
                        "item": aspect,
                        "question": f"Does the report cover the aspect: {aspect}",
                        "input": _window(report, str(item.get("evidence", "")) or aspect),
                        "judge": "covered" if item.get("covered") else "not covered",
                        "judge_reason": str(item.get("evidence", "")),
                    }
                )
        elif kind == "structure":
            title = _between(prompt, 'titled "', '"')
            for criterion in ("order", "clarity", "no_repetition", "focus"):
                grade = answer.get(criterion) or {}
                found.append(
                    base
                    | {
                        "item": f"{title}: {criterion}",
                        "question": f"Score 1-5 for {criterion}",
                        "input": prompt.split("<<<", 1)[-1][: WINDOW * 2],
                        "judge": str(grade.get("score")),
                        "judge_reason": grade.get("reason", ""),
                    }
                )
    return found


def pick(found: list[dict[str, Any]], size: int, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in found:
        by_kind[d["kind"]].append(d)
    chosen: list[dict[str, Any]] = []
    for kind, share in SHARES.items():
        pool = by_kind.get(kind, [])
        chosen += rng.sample(pool, min(len(pool), round(size * share)))
    rest = [d for d in found if d not in chosen]
    chosen += rng.sample(rest, min(len(rest), size - len(chosen)))
    return [
        d | {"n": n, "claude": "", "claude_reason": "", "person": "", "person_reason": ""}
        for n, d in enumerate(chosen, start=1)
    ]


def agreement(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Share of decisions whose final answer equals the judge's, overall and per kind."""
    rows = []
    for d in items:
        final = (d.get("person") or "").strip() or (d.get("claude") or "").strip()
        if final:
            rows.append((d["kind"], final.lower() == str(d["judge"]).lower(), bool((d.get("person") or "").strip())))
    result: dict[str, Any] = {"checked": len(rows), "by_person": sum(1 for r in rows if r[2])}
    result["overall"] = round(sum(r[1] for r in rows) / len(rows), 3) if rows else None
    for kind in sorted({r[0] for r in rows}):
        group = [r for r in rows if r[0] == kind]
        result[kind] = round(sum(r[1] for r in group) / len(group), 3)
    result["provisional"] = result["by_person"] < len(items)
    return result


def markdown(rounds: list[dict[str, Any]]) -> str:
    lines = [
        "# Judge check (E8)",
        "",
        "**A team member must read every line and confirm or change the answer in the `person` field of",
        "`eval/judge_check.json`, then run `uv run python scripts/judge_sample.py report`.** Until then the agreement",
        "below uses Claude's first reading and is provisional. The numbers in docs/EVALUATION_REPORT.md are trusted",
        f"only when the final agreement is at least {int(THRESHOLD * 100)}% overall and for every kind.",
        "",
    ]
    for r in rounds:
        score = agreement(r["items"])
        status = "provisional (Claude's reading)" if score["provisional"] else "final (checked by a person)"
        lines += [
            f"## Round {r['round']} (seed {r['seed']}): agreement {_pct(score['overall'])}, {status}",
            "",
            "Per kind: "
            + ", ".join(f"{k} {_pct(v)}" for k, v in score.items() if k in ("citation", "coverage", "structure")),
            "",
            f"Checked by: {r.get('checked_by') or '(not yet)'}",
            "",
            f"Notes: {r.get('notes') or '-'}",
            "",
            "| # | kind | item | judge | Claude | person | agrees |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for d in r["items"]:
            final = (d.get("person") or d.get("claude") or "").strip()
            agrees = "" if not final else ("yes" if final.lower() == str(d["judge"]).lower() else "**no**")
            lines.append(
                f"| {d['n']} | {d['kind']} | {_cell(d['item'])} | {d['judge']} | {d.get('claude') or ''} | "
                f"{d.get('person') or ''} | {agrees} |"
            )
        lines.append("")
        for d in r["items"]:
            lines += [
                f"### {r['round']}.{d['n']} {d['kind']}: {_cell(d['item'])}",
                "",
                f"- Question: {d['question']}",
                f"- Judge: **{d['judge']}**. {d['judge_reason']}",
                f"- Claude: {d.get('claude') or '-'}. {d.get('claude_reason') or ''}",
                f"- Person: {d.get('person') or '(to fill)'}. {d.get('person_reason') or ''}",
                "",
                "```text",
                d["input"].strip(),
                "```",
                "",
            ]
    return "\n".join(lines)


def _between(text: str, start: str, end: str) -> str:
    head = text.split(start, 1)
    return head[1].split(end, 1)[0] if len(head) == 2 else ""


def _window(text: str, anchor: str) -> str:
    """The part of `text` around the words it shares with `anchor` (at most 2 * WINDOW characters)."""
    lower = text.lower()
    hits = sorted(i for w in re.findall(r"[A-Za-z0-9.%$]{4,}", anchor) if (i := lower.find(w.lower())) >= 0)
    centre = hits[len(hits) // 2] if hits else 0
    start = max(0, centre - WINDOW)
    end = start + 2 * WINDOW
    return ("..." if start else "") + text[start:end] + ("..." if end < len(text) else "")


def _cell(text: str) -> str:
    return str(text).replace("|", "/").replace("\n", " ")[:90]


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.0f}%"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    choose = sub.add_parser("pick")
    choose.add_argument("--sample", type=int, default=20)
    choose.add_argument("--seed", type=int, default=7)
    sub.add_parser("report")
    args = parser.parse_args()
    rounds = json.loads(CHECK_JSON.read_text(encoding="utf-8")) if CHECK_JSON.exists() else []
    if args.command == "pick":
        found = decisions()
        if not found:
            print("No real judge decisions in eval/cache/judge yet: run an evaluation with the real model first.")
            return 1
        rounds.append(
            {
                "round": len(rounds) + 1,
                "seed": args.seed,
                "checked_by": "",
                "items": pick(found, args.sample, args.seed),
            }
        )
        CHECK_JSON.write_text(json.dumps(rounds, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Round {len(rounds)}: {len(rounds[-1]['items'])} decisions written to {CHECK_JSON.name}")
    CHECK_MD.write_text(markdown(rounds), encoding="utf-8")
    for r in rounds:
        print(f"Round {r['round']}: {agreement(r['items'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
