"""E5 (B2, part 3): structure and readability, and coverage, judged with the E1 judge.

    result = structure_score(report, judge)         # four scores from 1 to 5, their mean, a reason each
    cover = coverage_score(report, aspects, judge)  # covered aspects / all aspects (judge_coverage, on the E1 judge)

Structure: ONE judge call per report with the fixed rubric in eval/prompts.py (logical order, clarity, no repetition
between sections, each section on its own title). The judge sees the title, the section titles and the section texts
(citations removed, each cut to SECTION_MAX_CHARS). A score outside 1 to 5 fails validation, so the judge retries once.
The free counts from measure_report (repeated sentences, cut-off sentences, words per section) are put next to the
scores, so a judge score can be compared with a plain count. A report with only empty sections gets null scores with a
reason and costs no AI call.

Coverage: the same question, scoring and aspects as judge_coverage in eval/metrics/report_metrics.py (both use
coverage_from_verdicts), asked through the E1 judge, so it is cached and the model name and prompt version are saved.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from eval.judge import Judge
from eval.metrics.grounding import is_empty_section
from eval.metrics.report_metrics import coverage_body, coverage_from_verdicts, measure_report, plain_text
from eval.prompts import COVERAGE, STRUCTURE

SECTION_MAX_CHARS = 2500
CRITERIA = ("logical_order", "clarity", "no_repetition", "section_focus")


class Score(BaseModel):
    score: int = Field(ge=1, le=5)
    reason: str = Field(min_length=1, max_length=300)


class StructureAnswer(BaseModel):
    logical_order: Score
    clarity: Score
    no_repetition: Score
    section_focus: Score


class StructureResult(BaseModel):
    scores: dict[str, int | None]  # criterion -> 1..5, or None
    reasons: dict[str, str]
    mean: float | None
    counts: dict[str, Any]  # the free counts from measure_report, next to the judge's scores
    judge_model: str
    prompt_version: str
    error: str | None = None


class AspectVerdict(BaseModel):
    aspect: str
    covered: bool
    evidence: str = ""


class CoverageAnswer(BaseModel):
    aspects: list[AspectVerdict]


class CoverageResult(BaseModel):
    score: float | None
    covered: list[str]
    missing: list[str]
    evidence: dict[str, str]
    judge_model: str
    prompt_version: str
    error: str | None = None


def free_counts(report: dict[str, Any]) -> dict[str, Any]:
    measured = measure_report(report)
    return {
        "repeated_sentences": len(measured["repeated_sentences"]),
        "cut_off_sentences": len(measured["cut_off_sentences"]),
        "words_per_section": measured["words_per_section"],
    }


def structure_score(report: dict[str, Any], judge: Judge) -> StructureResult:
    counts = free_counts(report)
    sections = [s for s in report.get("sections", []) if not is_empty_section(s)]
    empty = {c: None for c in CRITERIA}
    base = {"counts": counts, "judge_model": judge.model_name, "prompt_version": STRUCTURE.version}
    if not sections:
        return StructureResult(scores=empty, reasons={}, mean=None, error="the report has only empty sections", **base)

    body = "\n\n".join(
        f"## {s.get('title', '')}\n{plain_text(s.get('text', ''))[:SECTION_MAX_CHARS]}" for s in sections
    )
    prompt = STRUCTURE.render(
        title=report.get("title") or report.get("topic") or "",
        titles="\n".join(f"{i}. {s.get('title', '')}" for i, s in enumerate(sections, 1)),
        sections=body,
    )
    answer = judge.ask(STRUCTURE.kind, STRUCTURE.version, prompt, StructureAnswer)
    if answer is None:
        return StructureResult(scores=empty, reasons={}, mean=None, error=judge.last_error or "no valid judge answer",
                               **base)  # fmt: skip
    scores = {c: getattr(answer, c).score for c in CRITERIA}
    return StructureResult(
        scores=scores,
        reasons={c: getattr(answer, c).reason for c in CRITERIA},
        mean=round(sum(scores.values()) / len(scores), 3),
        **base,
    )


def coverage_score(report: dict[str, Any], aspects: list[str], judge: Judge) -> CoverageResult:
    base = {"judge_model": judge.model_name, "prompt_version": COVERAGE.version}
    if not aspects:
        return CoverageResult(score=None, covered=[], missing=[], evidence={}, error="no expected aspects", **base)
    if not any(not is_empty_section(s) for s in report.get("sections", [])):
        return CoverageResult(score=0.0, covered=[], missing=list(aspects), evidence={}, **base)  # nothing written
    prompt = COVERAGE.render(aspects="\n".join(f"- {a}" for a in aspects), report=coverage_body(report))
    answer = judge.ask(COVERAGE.kind, COVERAGE.version, prompt, CoverageAnswer)
    if answer is None:
        return CoverageResult(score=None, covered=[], missing=[], evidence={},
                              error=judge.last_error or "no valid judge answer", **base)  # fmt: skip
    verdicts = {v.aspect.strip().lower(): v.covered for v in answer.aspects}
    result = coverage_from_verdicts(aspects, verdicts)
    evidence = {v.aspect: v.evidence for v in answer.aspects if v.covered and v.evidence}
    return CoverageResult(**result, evidence=evidence, **base)
