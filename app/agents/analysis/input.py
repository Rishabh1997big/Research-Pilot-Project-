"""D2 (A1): read a report into plain sections for the analysis agent.

    report = load_report(data)            # parse_report: the frozen report format, extra keys ignored
    views = section_views(report)         # one SectionView per section, in report order
    cited = sentences_citing(report)      # {source_id: [(section_id, sentence), ...]} for D4
    notes = citation_warnings(report)     # "[n] with no matching source" warnings

Citations are numeric markers: "[3]", "[2, 5]" and "[1][4]" (read with the chatbot's cited_source_ids, so both
modules agree). Only ids of real report sources are kept; a marker with no matching source becomes a warning and is
never passed on (nothing is invented). A section whose text is one of the research agent's fixed texts (no
information, failed, skipped) is `is_empty`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from app.agents.research.prompts import FIXED_TEXTS
from app.chatbot.kb.schema import Report, ReportSection, cited_source_ids, parse_report

# The same marker syntax as app.chatbot.kb.schema (tests check that no marker survives in text_plain).
MARKER = re.compile(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]")
_LEADING_MARKERS = re.compile(r"^(?:\s*\[\d{1,3}(?:\s*,\s*\d{1,3})*\])+")
_SPACES = re.compile(r"[ \t\f\v]+")
_SPACE_BEFORE_PUNCT = re.compile(r" +([.,;:!?)])")
_BLANK_LINES = re.compile(r"\n{3,}")
# A sentence ends at . ! ? (also "..."), followed by space and something that can start a sentence. "6.1" and
# "U.S. market" are not split; a marker after the full stop ("... [1] Next") is moved back to its sentence below.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\[\"'(“‘A-Z0-9])")

__all__ = ["SectionView", "citation_warnings", "load_report", "section_views", "sentences_citing"]


class SectionView(BaseModel):
    """One report section as the analysis agent reads it."""

    section_id: str
    index: int
    title: str
    text: str  # as written, with [n] markers
    text_plain: str  # markers removed, spaces tidied
    cited_source_ids: list[int]  # real source ids cited here, in order of first appearance
    word_count: int  # words in text_plain
    is_empty: bool  # the text is one of the three fixed texts


def load_report(data: Mapping[str, Any] | Report) -> Report:
    """A validated report (the frozen format). Raises ReportValidationError when it breaks the format."""
    return parse_report(data)


def is_fixed_text(text: str) -> bool:
    return text.strip() in FIXED_TEXTS


def plain_text(text: str) -> str:
    """`text` without citation markers, with spaces tidied ("in 2025 [1]." -> "in 2025.")."""
    text = MARKER.sub(" ", text)
    lines = [_SPACE_BEFORE_PUNCT.sub(r"\1", _SPACES.sub(" ", line)).strip() for line in text.splitlines()]
    return _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def section_views(report: Report) -> list[SectionView]:
    """One SectionView per section, in report order (by index)."""
    known = {source.id for source in report.sources}
    return [_view(section, known) for section in sorted(report.sections, key=lambda s: s.index)]


def sentences_citing(report: Report) -> dict[int, list[tuple[str, str]]]:
    """For every report source (in source id order): the (section_id, sentence) pairs that cite it, in report order.

    Sentences are as written, with their markers. A source nobody cites maps to [] (empty sections cite nothing)."""
    result: dict[int, list[tuple[str, str]]] = {source.id: [] for source in sorted(report.sources, key=lambda s: s.id)}
    for view in section_views(report):
        for sentence in split_sentences(view.text):
            for source_id in cited_source_ids(sentence):
                if source_id in result and (view.section_id, sentence) not in result[source_id]:
                    result[source_id].append((view.section_id, sentence))
    return result


def citation_warnings(report: Report) -> list[str]:
    """One warning per section that cites a source id the report does not have."""
    known = {source.id for source in report.sources}
    warnings = []
    for section in sorted(report.sections, key=lambda s: s.index):
        unknown = [n for n in cited_source_ids(section.text) if n not in known]
        if unknown:
            ids = ", ".join(f"[{n}]" for n in unknown)
            warnings.append(f"Section {section.section_id} cites {ids}, but the report has no such source; ignored.")
    return warnings


def split_sentences(text: str) -> list[str]:
    """The sentences of `text`. Each line (paragraph, list item) is split on its own; markers that follow a full
    stop belong to the sentence before them."""
    sentences: list[str] = []
    for line in text.splitlines():
        for part in _SENTENCE_END.split(line.strip()):
            lead = _LEADING_MARKERS.match(part)
            if lead and sentences:
                sentences[-1] = f"{sentences[-1]} {lead.group().strip()}"
                part = part[lead.end() :]
            part = part.strip()
            if part:
                sentences.append(part)
    return sentences


def _view(section: ReportSection, known: set[int]) -> SectionView:
    empty = is_fixed_text(section.text)
    text_plain = plain_text(section.text)
    return SectionView(
        section_id=section.section_id,
        index=section.index,
        title=section.title,
        text=section.text,
        text_plain=text_plain,
        cited_source_ids=[] if empty else [n for n in cited_source_ids(section.text) if n in known],
        word_count=len(text_plain.split()),
        is_empty=empty,
    )
