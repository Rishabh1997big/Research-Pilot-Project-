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
from app.chatbot.kb.schema import _MARKER as MARKER  # the chatbot's own citation pattern, shared so both agree
from app.chatbot.kb.schema import Report, ReportSection, cited_source_ids, parse_report

_MARKERS = rf"(?:{MARKER.pattern}\s*)+"  # one or more markers in a row: "[1]", "[2, 5]", "[1][4]", "[1] [4]"
_LEADING_MARKERS = re.compile(rf"^\s*{_MARKERS}")
_MARKERS_IN_PARENS = re.compile(
    rf"\(\s*{_MARKERS}(?:[,;]\s*{_MARKERS})*\)"
)  # "([1])", "([1], [2])": the brackets go too
_SPACES = re.compile(r"[ \t\f\v]+")
_SPACE_BEFORE_PUNCT = re.compile(r" +([.,;:!?)])")
_BLANK_LINES = re.compile(r"\n{3,}")
# A possible sentence end: . ! ? (also "..."), then space and something that can start a sentence. "6.1" is never a
# candidate; a candidate after an abbreviation ("Dr.", "e.g.") or an initial ("U.S.", "J.") is skipped below.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\[\"'(“‘A-Z0-9])|(?<=[。！？])\s*(?=\S)")  # D8: also 。！？ (no space)
# D8: Chinese and Japanese are written without spaces; each character counts as one word (close to real word counts,
# and far better than one "word" for a whole paragraph, which made such sections "too short to judge").
_CJK_CHAR = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_CJK_PUNCT = re.compile(r"[\u3000-\u303f\uff01-\uff0f\uff1a-\uff20]")
_LAST_WORD = re.compile(r"(\S+)\.$")
ABBREVIATIONS = frozenset(
    "mr mrs ms dr prof sr jr st mt no nos vs etc inc ltd co corp dept est approx fig figs al ca cf "
    "jan feb mar apr jun jul aug sep sept oct nov dec e.g i.e".split()
)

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
    text = MARKER.sub(" ", _MARKERS_IN_PARENS.sub(" ", text))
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
    """The sentences of `text`. Each line (paragraph, list item) is split on its own. Markers right after a full stop
    on the same line ("... growth. [1] Next") belong to the sentence before them; markers at the start of a line stay
    with that line's first sentence (they never move to a claim they were not written after)."""
    sentences: list[str] = []
    for line in text.splitlines():
        line_sentences: list[str] = []
        for part in _split_line(line.strip()):
            lead = _LEADING_MARKERS.match(part)
            if lead and line_sentences:
                line_sentences[-1] = f"{line_sentences[-1]} {lead.group().strip()}"
                part = part[lead.end() :]
            part = part.strip()
            if part:
                line_sentences.append(part)
        sentences += line_sentences
    return sentences


def count_words(text: str) -> int:
    """Words in `text`: space-separated words, with every Chinese or Japanese character counted as one word."""
    cjk = len(_CJK_CHAR.findall(text))
    rest = _CJK_PUNCT.sub(" ", _CJK_CHAR.sub(" ", text))
    return cjk + len(rest.split())


def _split_line(line: str) -> list[str]:
    parts, start = [], 0
    for end in _SENTENCE_END.finditer(line):
        if _ends_with_abbreviation(line[start : end.start()]):
            continue
        parts.append(line[start : end.start()])
        start = end.end()
    parts.append(line[start:])
    return parts


def _ends_with_abbreviation(text: str) -> bool:
    """True for text ending in "Dr.", "e.g.", "etc." or an initial ("U.S.", "J."): no sentence ends there."""
    word = _LAST_WORD.search(text)
    if not word:
        return False
    token = word.group(1).lower().lstrip("([\"'“‘")
    last = token.rsplit(".", 1)[-1]
    return token in ABBREVIATIONS or (len(last) == 1 and last.isalpha())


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
        word_count=count_words(text_plain),
        is_empty=empty,
    )
