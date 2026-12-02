"""E5 (B2): structure and readability, and the coverage check, both through the cached judge.

    result = structure_score(report, judge)     # order, clarity, no_repetition, focus (1 to 5), mean, reasons, counts
    result = coverage(report, aspects, judge)   # judge_coverage from report_metrics, unchanged, but cached

Structure: ONE judge call per report with a fixed rubric (eval/prompts.STRUCTURE_PROMPT). The judge sees the title and
every written section (citations removed, each cut to MAX_SECTION_CHARS). A score outside 1 to 5 is an invalid answer
(retried once by the judge). The free counts of measure_report (repeated sentences, cut-off sentences, words per
section) are returned next to it, so a judged score can be compared with a plain count. A report with no written
section gives no score (None, with the reason) and no AI call.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from eval.judge import Judge
from eval.metrics.report_metrics import judge_coverage, measure_report, plain_text
from eval.prompts import COVERAGE_VERSION, STRUCTURE_PROMPT, STRUCTURE_VERSION

CRITERIA = ("order", "clarity", "no_repetition", "focus")
MAX_SECTION_CHARS = 2500
FIXED_STARTS = ("No reliable information found", "This section could not be written", "This section was not researched")

__all__ = ["CRITERIA", "coverage", "structure_score"]


class Grade(BaseModel):
    model_config = ConfigDict(extra="ignore")

    score: int = Field(ge=1, le=5)
    reason: str = ""


class StructureGrades(BaseModel):
    model_config = ConfigDict(extra="ignore")

    order: Grade
    clarity: Grade
    no_repetition: Grade
    focus: Grade


class CoverageItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    aspect: str
    covered: bool
    evidence: str = ""


class CoverageAnswer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    aspects: list[CoverageItem]


def structure_score(report: dict[str, Any], judge: Judge) -> dict[str, Any]:
    counts = measure_report(report)
    plain_counts = {
        "repeated_sentences": len(counts["repeated_sentences"]),
        "cut_off_sentences": len(counts["cut_off_sentences"]),
        "words_per_section": counts["words_per_section"],
    }
    written = [s for s in report.get("sections", []) if not s.get("text", "").strip().startswith(FIXED_STARTS)]
    if not written:
        return {"mean": None, "error": "no written section to grade", "counts": plain_counts}
    body = "\n\n".join(f"## {s.get('title', '')}\n{_cut(plain_text(s.get('text', '')))}" for s in written)
    title = " ".join(str(report.get("title", "")).split()).replace('"', "'")
    prompt = STRUCTURE_PROMPT.format(title=title, report=body.replace("<<<", "<< <").replace(">>>", "> >>"))
    verdict = judge.ask("structure", STRUCTURE_VERSION, prompt, StructureGrades)
    if verdict.value is None:
        return {"mean": None, "error": f"structure judge: {verdict.error}", "counts": plain_counts}
    grades = {name: getattr(verdict.value, name) for name in CRITERIA}
    return {
        **{name: grade.score for name, grade in grades.items()},
        "mean": round(sum(g.score for g in grades.values()) / len(CRITERIA), 2),
        "reasons": {name: grade.reason[:200] for name, grade in grades.items()},
        "counts": plain_counts,
    }


def coverage(report: dict[str, Any], aspects: list[str], judge: Judge) -> dict[str, Any]:
    """report_metrics.judge_coverage with its own prompt and scoring, its one AI call made through the cached judge."""

    def ask(prompt: str) -> str:
        verdict = judge.ask("coverage", COVERAGE_VERSION, prompt, CoverageAnswer)
        if verdict.value is None:
            raise ValueError(verdict.error or "no answer")
        return verdict.value.model_dump_json()

    return judge_coverage(report, aspects, ask)


def _cut(text: str) -> str:
    return text if len(text) <= MAX_SECTION_CHARS else text[:MAX_SECTION_CHARS].rsplit(" ", 1)[0] + " ..."
