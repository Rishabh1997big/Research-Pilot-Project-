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


NEGATIVE = {"citation_support": {"partial", "no"}, "claim_support": {"partly", "unsupported"},
            "coverage": {"not covered"}}  # fmt: skip


def is_negative(item: dict[str, Any]) -> bool:
    """A decision where the judge found a problem (structure: a score of 3 or lower)."""
    if item["kind"] == "structure":
        return int(item["answer"]) <= 3
    return item["answer"] in NEGATIVE[item["kind"]]


def decisions(run_name: str, results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    """Every judged decision in a run's detail files (judge errors and unjudged items are left out)."""
    found: list[dict[str, Any]] = []
    for path in sorted((results_dir / run_name).glob("t*.json")):
        d = json.loads(path.read_text(encoding="utf-8"))
        topic = d["topic_id"]
        before = len(found)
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
        for item in found[before:]:
            item["run"] = run_name
            item["report"] = d.get("report", {})
    return found


def decisions_many(run_names: list[str], results_dir: Path = RESULTS_DIR) -> list[dict[str, Any]]:
    return [item for name in run_names for item in decisions(name, results_dir)]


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
        return f"Aspect: {item['aspect']} (the judge read the whole report: {item['topic']})" + coverage_context(item)
    if item["kind"] == "structure":
        return (f"Criterion: {item['criterion']} (the judge read all section titles and texts of {item['topic']})"
                + structure_context(item))  # fmt: skip
    finder = page_text or _page_finder()
    texts = [(sid, finder(url)) for sid, url in zip(item["sources"], item["urls"], strict=False) if url]
    size = PAGE_MAX_CHARS if len(texts) <= 1 else max(MIN_EXCERPT_CHARS, PAGE_MAX_CHARS // len(texts))
    pages = "\n\n".join(f"[{sid}] {excerpt(page.text, item['sentence'], size) if page else '(no page text)'}"
                        for sid, page in texts)  # fmt: skip
    where = f"{item['topic']} {item['section']}"
    return f"Sentence ({where}): {item['sentence']}\n\nPage excerpt(s) the judge was given:\n{pages}"


ASPECT_STOPWORDS = frozenset("and or of the a an in on for to with by key its their how what main".split())


def coverage_context(item: dict[str, Any]) -> str:
    """The report text a person needs to check a coverage decision: where the judge's evidence is, or, for "not
    covered", the report sentences that share the most words with the aspect."""
    from eval.metrics.report_metrics import plain_text, sentences

    report = item.get("report") or {}
    rows = [(s["section_id"], plain_text(x)) for s in report.get("sections", []) for x in sentences(s.get("text", ""))]
    if not rows:
        return ""
    evidence = (item.get("reason") or "").strip()
    if evidence:
        hit = next(((sid, text) for sid, text in rows if evidence[:40] in text), None)
        where = f"in {hit[0]}: \"{hit[1]}\"" if hit else "NOT found word for word in the report"
        return f"\n\nThe judge's evidence, {where}"
    def stems(text: str) -> set[str]:  # first 6 letters: "classify" ~ "classification", "taxonomy" ~ "taxonomies"
        return {w[:6] for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in ASPECT_STOPWORDS}

    words = stems(item["aspect"])
    scored = sorted(((len(words & stems(t)), sid, t) for sid, t in rows), key=lambda r: -r[0])
    close = [f"- {sid}: {t}" for n, sid, t in scored[:3] if n >= 2]
    return ("\n\nReport sentences closest to the aspect (to check that it is really missing):\n" + "\n".join(close)
            if close else "\n\nNo report sentence shares two or more words with the aspect.")  # fmt: skip


def structure_context(item: dict[str, Any]) -> str:
    """Section titles, sizes, repeated-sentence count and each section's opening, to check a structure score."""
    from eval.metrics.report_metrics import measure_report, plain_text

    report = item.get("report") or {}
    if not report.get("sections"):
        return ""
    m = measure_report(report)
    lines = [f"\n\nRepeated sentences between sections (plain count): {len(m['repeated_sentences'])}"]
    for s in report["sections"]:
        lines.append(f"- {s['section_id']} {s.get('title', '')} ({m['words_per_section'].get(s['section_id'])} words): "
                     f"{plain_text(s.get('text', ''))[:220]}...")  # fmt: skip
    return "\n".join(lines)


def _page_finder() -> Any:
    """Offline page text: the research cache first, then the pages E3 fetched during the run (eval/cache/pages/),
    which is where the judge's page came from when the research cache had none. Never the web."""
    from app.tools.cache import DiskCache
    from app.tools.reader import READER_VERSION
    from app.tools.search import canonical_url
    from eval.metrics.citations import FETCH_CACHE_DIR, PageText, page_finder

    research = page_finder(RESEARCH_CACHE_DIR / "pages", fetch=False)
    fetched = DiskCache(FETCH_CACHE_DIR, ttl_hours=0, mode="readonly")

    def find(url: str) -> Any:
        page = research(url)
        if page is not None:
            return page
        value = fetched.get(f"page|v{READER_VERSION}|{canonical_url(url)}")
        if isinstance(value, dict) and value.get("status") == "ok" and value.get("text"):
            return PageText(value["text"], "fetched")
        return None

    return find


def render_round(run_name: str, seed: int, round_no: int, chosen: list[dict[str, Any]], page_text: Any = None,
                 note: str = "") -> str:  # fmt: skip
    lines = [f"## Round {round_no}: run {run_name}, seed {seed}", ""] + ([note, ""] if note else []) + [
             "| # | Kind | Judge | Person | Person's reason | Agree |", "|---|---|---|---|---|---|"]  # fmt: skip
    for n, item in enumerate(chosen, 1):
        lines.append(f"| {n} | {item['kind']} | {item['answer']} |  |  |  |")
    lines.append("")
    for n, item in enumerate(chosen, 1):
        quoted = judge_input(item, page_text).replace("\n", "\n> ")
        where = item["topic"] + (f", {item['run']}" if item.get("run") else "")
        lines += [f"### {n}. {item['kind']} ({where})", "", f"> {quoted}", "",
                  f"**Judge:** {item['answer']}. {item['reason']}", ""]  # fmt: skip
    return "\n".join(lines)


HEADER = """# Judge check (E8)

**This check is not finished until a team member has read every decision of every round and confirmed or changed
each Person answer.** The Person columns are first PRE-FILLED by the assistant (Claude) that ran E8, from the inputs
shown here and the full report texts (eval/results/<run>/<topic>.json); no Person answer counts as a person's
check until a team member has confirmed it and signed below.

Checked by: ____________________   Date (YYYY-MM-DD): __________
Person check: ___ of the decisions confirmed unchanged; changed: ______________________ (row numbers and why)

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
    parser.add_argument("runs", nargs="*", help="run name(s) whose detail files to sample")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--round", type=int, default=1)
    parser.add_argument("--append", action="store_true", help="add a round to the existing file")
    parser.add_argument("--negative", action="store_true",
                        help="only decisions where the judge found a problem (to test its negative answers)")
    parser.add_argument("--exclude-topics", default="", help="comma-separated topic ids to leave out")
    parser.add_argument("--score", action="store_true", help="print agreement from the filled-in file")
    parser.add_argument("--file", type=Path, default=CHECK_FILE)
    args = parser.parse_args(argv)

    if args.score:
        for n, rows in enumerate(read_rounds(args.file.read_text(encoding="utf-8")), 1):
            print(f"Round {n}: {agreement(rows)}")
        return 0
    if not args.runs:
        parser.error("give one or more run names, or --score")
    excluded = {t.strip() for t in args.exclude_topics.split(",") if t.strip()}
    pool = [i for i in decisions_many(args.runs) if i["topic"] not in excluded]
    if args.negative:
        pool = [i for i in pool if is_negative(i)]
    chosen = sample(pool, args.seed)
    if not chosen:
        print(f"No judge decisions in {', '.join(args.runs)} with these filters")
        return 1
    note = ("Follow-up sample of decisions where the judge found a problem (no / partial / partly / unsupported / not "
            "covered / structure 3 or lower)" if args.negative else "")  # fmt: skip
    if excluded:
        note += f"{'; ' if note else ''}topics left out: {', '.join(sorted(excluded))}"
    block = render_round(" + ".join(args.runs), args.seed, args.round, chosen, note=note)
    if args.append and args.file.exists():
        args.file.write_text(args.file.read_text(encoding="utf-8").rstrip() + "\n\n" + block + "\n", encoding="utf-8")
    else:
        args.file.write_text(HEADER + "\n" + block + "\n", encoding="utf-8")
    kinds = {k: sum(i["kind"] == k for i in chosen) for k in KINDS}
    print(f"Wrote {len(chosen)} decisions to {args.file} {kinds}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
