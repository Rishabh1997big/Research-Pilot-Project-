"""E8 (B6): check the judge: 20 of its decisions, spread over the kinds, for a person to check.

    uv run python scripts/judge_sample.py v2-dec                         # writes eval/judge_check.md (round 1)
    uv run python scripts/judge_sample.py v2-dec --round 2 --append      # a fresh sample after a prompt change
    uv run python scripts/judge_sample.py --score                        # agreement from the filled-in file

Decisions come from a real run's detail files (eval/results/<run>/<topic>.json, written by eval/run_eval.py):
citation support (E3), claim support (E4), coverage per aspect and structure per criterion (E5). The sample is drawn
with a fixed seed, so the same seed gives the same sample; it takes 5 per kind (fewer only when a kind has fewer, then
filled from the others). For each decision it writes what the judge saw (the sentence or claim and the exact page
excerpt it was given, rebuilt with the same deterministic excerpt function; the aspect; the criterion), the judge's
answer and reason, and empty "Person" columns.

Agreement = decisions where the final (person-checked) answer matches the judge / all checked decisions, overall and
per kind. A row counts only when its Person answer is filled in.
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

from eval.config import RESEARCH_CACHE_DIR, RESULTS_DIR  # noqa: E402

CHECK_FILE = ROOT / "eval" / "judge_check.md"
KINDS = ("citation_support", "claim_support", "coverage", "structure")
PER_KIND = 5
SAMPLE_SIZE = 20
DEFAULT_SEED = 20261201
ROW = re.compile(r"^\| (\d+) \| (\w+) \| ([^|]*) \| ([^|]*) \| ([^|]*) \| ([^|]*) \|$")


def decisions(run_name: str, results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    """Every judged decision in a run's detail files (judge errors and unjudged items are left out)."""
    found: list[dict[str, Any]] = []
    for path in sorted((results_dir / run_name).glob("t*.json")):
        d = json.loads(path.read_text(encoding="utf-8"))
        topic = d["topic_id"]
        for c in (d.get("citations") or {}).get("citations", []):
            if c.get("verdict"):
                found.append({"kind": "citation_support", "topic": topic, "section": c["section_id"],
                              "sentence": c["sentence"], "sources": [c["source_id"]], "urls": [c["url"]],
                              "answer": c["verdict"], "reason": c.get("reason", "")})  # fmt: skip
        sources = {int(s["id"]): s.get("url") for s in d.get("report", {}).get("sources", [])}
        for c in (d.get("grounding") or {}).get("claims", []):
            if c.get("verdict"):
                found.append({"kind": "claim_support", "topic": topic, "section": c["section_id"],
                              "sentence": c["claim"], "sources": c["pages_used"],
                              "urls": [sources.get(s) for s in c["pages_used"]], "answer": c["verdict"],
                              "reason": c.get("reason", "")})  # fmt: skip
        cov = d.get("coverage") or {}
        if cov.get("score") is not None:
            for aspect in cov.get("covered", []) + cov.get("missing", []):
                covered = aspect in cov.get("covered", [])
                found.append({"kind": "coverage", "topic": topic, "aspect": aspect,
                              "answer": "covered" if covered else "not covered",
                              "reason": (cov.get("evidence") or {}).get(aspect, "")})  # fmt: skip
        st = d.get("structure") or {}
        for criterion, score in (st.get("scores") or {}).items():
            if score is not None:
                found.append({"kind": "structure", "topic": topic, "criterion": criterion, "answer": str(score),
                              "reason": (st.get("reasons") or {}).get(criterion, "")})  # fmt: skip
    return found


def sample(items: list[dict[str, Any]], seed: int = DEFAULT_SEED, size: int = SAMPLE_SIZE) -> list[dict[str, Any]]:
    """`size` decisions with a fixed seed: PER_KIND of each kind, topped up from the rest when a kind is short."""
    rng = random.Random(seed)
    by_kind: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_kind[item["kind"]].append(item)
    chosen: list[dict[str, Any]] = []
    for kind in KINDS:
        pool = by_kind.get(kind, [])
        chosen += rng.sample(pool, min(PER_KIND, len(pool)))
    rest = [i for i in items if i not in chosen]
    if len(chosen) < size and rest:
        chosen += rng.sample(rest, min(size - len(chosen), len(rest)))
    return sorted(chosen[:size], key=lambda i: (KINDS.index(i["kind"]), i["topic"]))


def judge_input(item: dict[str, Any], page_text: Any = None) -> str:
    """What the judge saw for a decision, rebuilt exactly (the page excerpt comes from the same function)."""
    from eval.metrics.citations import PAGE_MAX_CHARS, excerpt
    from eval.metrics.grounding import MIN_EXCERPT_CHARS

    if item["kind"] == "coverage":
        return f"Aspect: {item['aspect']} (the judge read the whole report: {item['topic']})"
    if item["kind"] == "structure":
        return f"Criterion: {item['criterion']} (the judge read all section titles and texts of {item['topic']})"
    finder = page_text or _page_finder()
    texts = [(sid, finder(url)) for sid, url in zip(item["sources"], item["urls"], strict=False) if url]
    size = PAGE_MAX_CHARS if len(texts) <= 1 else max(MIN_EXCERPT_CHARS, PAGE_MAX_CHARS // len(texts))
    pages = "\n\n".join(f"[{sid}] {excerpt(page.text, item['sentence'], size) if page else '(no page text)'}"
                        for sid, page in texts)  # fmt: skip
    where = f"{item['topic']} {item['section']}"
    return f"Sentence ({where}): {item['sentence']}\n\nPage excerpt(s) the judge was given:\n{pages}"


def _page_finder() -> Any:
    from eval.metrics.citations import page_finder

    return page_finder(RESEARCH_CACHE_DIR / "pages", fetch=False)


def render_round(run_name: str, seed: int, round_no: int, chosen: list[dict[str, Any]], page_text: Any = None) -> str:
    lines = [f"## Round {round_no}: run {run_name}, seed {seed}", "",
             "| # | Kind | Judge | Person | Person's reason | Agree |", "|---|---|---|---|---|---|"]  # fmt: skip
    for n, item in enumerate(chosen, 1):
        lines.append(f"| {n} | {item['kind']} | {item['answer']} |  |  |  |")
    lines.append("")
    for n, item in enumerate(chosen, 1):
        quoted = judge_input(item, page_text).replace("\n", "\n> ")
        lines += [f"### {n}. {item['kind']} ({item['topic']})", "", f"> {quoted}", "",
                  f"**Judge:** {item['answer']}. {item['reason']}", ""]  # fmt: skip
    return "\n".join(lines)


HEADER = """# Judge check (E8)

**This check is not finished until a team member has read all 20 decisions of the latest round and confirmed or
changed each Person answer below.** The Person columns are first filled in by the assistant that ran E8, from the
inputs shown; a person must check every line, change any answer they disagree with, and sign below.

Checked by: ____________________   Date: __________

How to read a row: Judge = the judge's answer; Person = the checked answer (citation support: yes / partial / no;
claim support: supported / partly / unsupported; coverage: covered / not covered; structure: 1-5, and within 1 of the
judge counts as agreeing). Agree = yes when Person matches the judge. Agreement must be 80% or more overall and for
every kind; otherwise the prompt of that kind is changed (with a new version), the metric rerun on the same topics
and a fresh sample taken, as a new round below.
"""


def agrees(kind: str, judge: str, person: str) -> bool:
    if kind == "structure":
        try:
            return abs(int(judge) - int(person)) <= 1
        except ValueError:
            return False
    return judge.strip().lower() == person.strip().lower()


def agreement(rows: list[tuple[str, str, str]]) -> dict[str, Any]:
    """rows: (kind, judge, person) for checked rows. Overall and per-kind agreement (None when a kind has no rows)."""
    per: dict[str, list[bool]] = defaultdict(list)
    for kind, judge, person in rows:
        per[kind].append(agrees(kind, judge, person))
    flat = [ok for oks in per.values() for ok in oks]
    return {
        "checked": len(flat),
        "overall": round(sum(flat) / len(flat), 3) if flat else None,
        "per_kind": {k: round(sum(v) / len(v), 3) for k, v in sorted(per.items())},
    }


def read_rounds(text: str) -> list[list[tuple[str, str, str]]]:
    """The checked rows of every round in judge_check.md: (kind, judge, person) where Person is filled in."""
    rounds: list[list[tuple[str, str, str]]] = []
    for line in text.splitlines():
        if line.startswith("## Round "):
            rounds.append([])
        match = ROW.match(line.strip())
        if match and rounds:
            _, kind, judge, person, _, _ = (g.strip() for g in match.groups())
            if person:
                rounds[-1].append((kind, judge, person))
    return rounds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", nargs="?", help="run name whose detail files to sample")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--round", type=int, default=1)
    parser.add_argument("--append", action="store_true", help="add a round to the existing file")
    parser.add_argument("--score", action="store_true", help="print agreement from the filled-in file")
    parser.add_argument("--file", type=Path, default=CHECK_FILE)
    args = parser.parse_args(argv)

    if args.score:
        for n, rows in enumerate(read_rounds(args.file.read_text(encoding="utf-8")), 1):
            print(f"Round {n}: {agreement(rows)}")
        return 0
    if not args.run:
        parser.error("give a run name, or --score")
    chosen = sample(decisions(args.run), args.seed)
    if not chosen:
        print(f"No judge decisions in {RESULTS_DIR / args.run}")
        return 1
    block = render_round(args.run, args.seed, args.round, chosen)
    if args.append and args.file.exists():
        args.file.write_text(args.file.read_text(encoding="utf-8").rstrip() + "\n\n" + block + "\n", encoding="utf-8")
    else:
        args.file.write_text(HEADER + "\n" + block + "\n", encoding="utf-8")
    kinds = {k: sum(i["kind"] == k for i in chosen) for k in KINDS}
    print(f"Wrote {len(chosen)} decisions to {args.file} {kinds}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
