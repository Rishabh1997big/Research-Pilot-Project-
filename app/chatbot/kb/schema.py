"""The report format shared with the research agent (RAGBOT_TASKS.md section 3.2, frozen in CONTRACT_FREEZE).

A report is sections + sources. Section text cites sources with numeric markers: `[1]`, `[1, 2]` or `[1][2]`.

Rules enforced by `validate_report` (raises ReportValidationError listing every problem):
  - `report_id` and every `section_id` match ^[A-Za-z0-9_-]{1,64}$ (they become file names and store keys)
  - non-empty title, at least one section, unique section ids, unique section indexes (1, 2, 3 ...)
  - every section has non-empty text (empty sections use fixed texts such as "No reliable information found ...")
  - source ids are unique positive integers and every source URL is http(s)

A marker that points to a source that does not exist is NOT an error here: ingestion records it as
`unknown_source_ids` so one bad citation never blocks a whole report. Unknown extra keys sent by the research agent
(version, warnings, metrics, ...) are ignored.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.chatbot.models import utc_now

ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MARKER = re.compile(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]")


class ReportValidationError(ValueError):
    """The report does not follow the contract. `problems` lists every reason in plain English."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("; ".join(problems))


class ReportSource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int  # 1-based, unique in the report; appears in section text as [id]
    url: str
    title: str = ""
    status: Literal["verified", "unverified", "broken"] | None = None


class ReportSection(BaseModel):
    model_config = ConfigDict(extra="ignore")

    section_id: str  # stable slug like "s3"; never changes when the section is edited
    index: int  # 1-based display order
    title: str
    text: str  # markdown with [n] citation markers


class Report(BaseModel):
    model_config = ConfigDict(extra="ignore")

    report_id: str
    title: str
    topic: str = ""
    sections: list[ReportSection]
    sources: list[ReportSource] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now)

    def source_by_id(self) -> dict[int, ReportSource]:
        return {source.id: source for source in self.sources}

    def section(self, section_id: str) -> ReportSection | None:
        return next((s for s in self.sections if s.section_id == section_id), None)


def cited_source_ids(text: str) -> list[int]:
    """The source ids cited in `text`, in order of first appearance, each once.

    "a [1] b [2, 3] c [1][4]" -> [1, 2, 3, 4]. Internal "[S1]" markers and "[ 5 ]" are not citations."""
    seen: dict[int, None] = {}
    for group in _MARKER.findall(text):
        for part in group.split(","):
            seen.setdefault(int(part.strip()), None)
    return list(seen)


def _duplicates(values: list[Any]) -> str:
    """The values that occur more than once, sorted and comma-separated ("" when there are none)."""
    return ", ".join(str(v) for v in sorted({v for v in values if values.count(v) > 1}))


def _section_problems(section: ReportSection) -> list[str]:
    problems = []
    if not ID_PATTERN.match(section.section_id):
        problems.append(f"section_id {section.section_id!r} must match {ID_PATTERN.pattern}")
    if section.index < 1:
        problems.append(f"section {section.section_id!r} has index {section.index}; indexes start at 1")
    if not section.title.strip():
        problems.append(f"section {section.section_id!r} has an empty title")
    if not section.text.strip():
        problems.append(f"section {section.section_id!r} has empty text (use the fixed 'no information' text)")
    return problems


def _source_problems(source: ReportSource) -> list[str]:
    problems = []
    if source.id < 1:
        problems.append(f"source id {source.id} must be 1 or more")
    if not source.url.lower().startswith(("http://", "https://")):
        problems.append(f"source {source.id} url must start with http:// or https://")
    return problems


def report_problems(report: Report) -> list[str]:
    """Every contract problem in `report` (empty list = valid)."""
    problems: list[str] = []
    if not ID_PATTERN.match(report.report_id):
        problems.append(f"report_id {report.report_id!r} must match {ID_PATTERN.pattern}")
    if not report.title.strip():
        problems.append("title must not be empty")
    if not report.sections:
        problems.append("a report needs at least one section")
    for section in report.sections:
        problems += _section_problems(section)
    for source in report.sources:
        problems += _source_problems(source)
    for label, values in (
        ("section_id", [s.section_id for s in report.sections]),
        ("section index", [s.index for s in report.sections]),
        ("source id", [s.id for s in report.sources]),
    ):
        if duplicates := _duplicates(values):
            problems.append(f"duplicate {label}: {duplicates}")
    return problems


def validate_report(report: Report) -> Report:
    """Return `report` if it follows the contract, else raise ReportValidationError with every problem."""
    problems = report_problems(report)
    if problems:
        raise ReportValidationError(problems)
    return report


def parse_report(data: Mapping[str, Any] | Report) -> Report:
    """Build and validate a Report from JSON-like data. Wrong types and contract problems both raise
    ReportValidationError (never a raw pydantic error), so callers handle one exception type."""
    if isinstance(data, Report):
        return validate_report(data)
    try:
        report = Report.model_validate(data)
    except ValidationError as exc:
        problems = [f"{'.'.join(str(p) for p in err['loc']) or 'report'}: {err['msg']}" for err in exc.errors()]
        raise ReportValidationError(problems) from None
    return validate_report(report)
