"""E10: the evaluation report's numbers, built from two run files only, and a check that a report still matches them.

    a, b = load_run("v1-dec"), load_run("v2-dec")
    print(family_table(a, b, "citations"))          # | Metric | v1 | v2 | Difference |, overall
    print(kind_table(a, b, "citations", kinds))     # the same per topic kind
    problems = check_report(Path("docs/EVALUATION_REPORT.md").read_text(), a, b)   # [] when every number matches

Overall values are the mean over the topics BOTH runs finished (so v1 and v2 compare the same topics); a null is left
out of a mean, never counted as 0. The report's tables are written by these functions, and check_report recomputes
every table row whose first cell is a metric name (or "kind: metric") and lists each number that differs.
"""

from __future__ import annotations

import re
from typing import Any

from eval.results import RunResult

# metric family -> (title, [(group, metric, label)])
FAMILIES: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "citations": ("Citations and grounding", [
        ("report_metrics", "citation_validity", "Citation validity"),
        ("report_metrics", "citation_validity_checked", "Citation validity (checkable only)"),
        ("report_metrics", "hallucination_rate", "Hallucination rate"),
    ]),
    "coverage": ("Coverage and structure", [
        ("report_metrics", "coverage", "Coverage"),
        ("report_metrics", "structure_mean", "Structure mean (1-5)"),
    ]),
    "structure": ("Structure scores (1-5)", [
        ("report_metrics", "structure_logical_order", "Logical order"),
        ("report_metrics", "structure_clarity", "Clarity"),
        ("report_metrics", "structure_no_repetition", "No repetition"),
        ("report_metrics", "structure_section_focus", "Section focus"),
    ]),
    "sources": ("Source diversity", [
        ("report_metrics", "sources", "Sources"),
        ("report_metrics", "domains", "Domains"),
        ("report_metrics", "max_domain_share", "Largest share of one domain"),
    ]),
    "chat": ("Chat quality", [
        ("chatbot_metrics", "refusal_recall", "Refusal recall"),
        ("chatbot_metrics", "wrong_refusal_rate", "Wrong refusals"),
        ("chatbot_metrics", "retrieval_hit_rate", "Retrieval hit rate"),
        ("chatbot_metrics", "faithfulness", "Faithfulness"),
        ("chatbot_metrics", "answer_relevancy", "Answer relevancy"),
        ("chatbot_metrics", "context_precision", "Context precision"),
        ("chatbot_metrics", "context_recall", "Context recall"),
    ]),
    "system": ("Time and cost", [
        ("system_metrics", "latency_s", "Research time (s)"),
        ("system_metrics", "llm_calls", "Research AI calls"),
        # judge_calls is left out: in the E9 runs it held the judge's running total for the session, not per topic
        ("system_metrics", "chat_latency_p95_ms", "Chat answer time p95 (ms)"),
    ]),
}  # fmt: skip
LABELS = {label: (group, metric) for _, metrics in FAMILIES.values() for group, metric, label in metrics}
NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def common_topics(a: RunResult, b: RunResult) -> list[str]:
    done_b = {t.topic_id for t in b.topics if t.status == "done"}
    return [t.topic_id for t in a.topics if t.status == "done" and t.topic_id in done_b]


def mean_of(run: RunResult, group: str, metric: str, topics: list[str]) -> float | None:
    by_id = {t.topic_id: t for t in run.topics}
    values = [getattr(by_id[t], group).get(metric) for t in topics]
    present = [v for v in values if v is not None]
    return round(sum(present) / len(present), 3) if present else None


def fmt(value: float | None) -> str:
    if value is None:
        return "-"
    if abs(value) >= 100:
        return f"{value:.0f}"
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text if text not in ("", "-0") else "0"


def fmt_diff(a: float | None, b: float | None) -> str:
    if a is None or b is None:
        return "-"
    d = round(b - a, 3)
    return "0" if d == 0 else ("+" if d > 0 else "") + fmt(d)


def overall(a: RunResult, b: RunResult, group: str, metric: str, topics: list[str] | None = None) -> tuple:
    topics = common_topics(a, b) if topics is None else topics
    va, vb = mean_of(a, group, metric, topics), mean_of(b, group, metric, topics)
    return va, vb


def family_table(a: RunResult, b: RunResult, family: str) -> str:
    title, metrics = FAMILIES[family]
    rows = [f"| Metric | {a.version_tag} | {b.version_tag} | Difference |", "|---|---|---|---|"]
    for group, metric, label in metrics:
        va, vb = overall(a, b, group, metric)
        rows.append(f"| {label} | {fmt(va)} | {fmt(vb)} | {fmt_diff(va, vb)} |")
    return "\n".join(rows)


def kind_table(a: RunResult, b: RunResult, family: str, kinds: dict[str, str]) -> str:
    """Per topic kind: one row per (kind, metric) as "kind: label", over the topics of that kind both runs finished."""
    title, metrics = FAMILIES[family]
    topics = common_topics(a, b)
    rows = [f"| Kind: metric | {a.version_tag} | {b.version_tag} | Difference |", "|---|---|---|---|"]
    for kind in sorted({kinds.get(t, "other") for t in topics}):
        of_kind = [t for t in topics if kinds.get(t, "other") == kind]
        for group, metric, label in metrics:
            va, vb = overall(a, b, group, metric, of_kind)
            rows.append(f"| {kind}: {label} | {fmt(va)} | {fmt(vb)} | {fmt_diff(va, vb)} |")
    return "\n".join(rows)


def chart_values(a: RunResult, b: RunResult, family: str) -> list[tuple[str, float | None, float | None]]:
    """(label, v1, v2) for a family's chart: the same overall values as its table."""
    return [(label, *overall(a, b, group, metric)) for group, metric, label in FAMILIES[family][1]]


def check_report(text: str, a: RunResult, b: RunResult, kinds: dict[str, str] | None = None) -> list[str]:
    """Every table row of the report whose first cell is a metric label (or "kind: label"), recomputed from the run
    files; one line per number that differs. Rows that are not metric rows are ignored."""
    topics = common_topics(a, b)
    problems: list[str] = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")] if line.strip().startswith("|") else []
        if len(cells) != 4:
            continue
        first = cells[0]
        kind, _, label = first.rpartition(": ") if ": " in first else ("", "", first)
        if label not in LABELS:
            continue
        group, metric = LABELS[label]
        of_kind = topics if not kind else [t for t in topics if (kinds or {}).get(t, "other") == kind]
        va, vb = overall(a, b, group, metric, of_kind)
        expected = [fmt(va), fmt(vb), fmt_diff(va, vb)]
        if cells[1:] != expected:
            problems.append(f"{first}: report says {cells[1:]}, the run files give {expected}")
    return problems


def numbers_in(text: str) -> list[str]:
    return [c for c in re.split(r"[\s|]+", text) if NUMBER.match(c)]


def summary_numbers(a: RunResult, b: RunResult) -> dict[str, Any]:
    """Counts the report quotes in its text: topics compared, topics not compared."""
    topics = common_topics(a, b)
    every = {t.topic_id for t in a.topics + b.topics}
    return {"compared": len(topics), "not_compared": sorted(every - set(topics))}
