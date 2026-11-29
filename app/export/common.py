"""What every download format shares: the report reduced to plain parts, the file name, the list of formats.

The report JSON is the frozen contract (docs/tasks/RAGBOT_TASKS.md 3.2); exporters only read it and never change it.
Text is copied as written: the numeric [n] citations stay in the text and the source list keeps the same numbers.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

FORMATS: dict[str, str] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown; charset=utf-8",
}
SLUG_MAX = 60
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f￾￿]")  # characters a .docx (XML) cannot hold
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
MUTED = {"failed", "no_info"}  # sections whose text is one of the fixed "nothing found" sentences


@dataclass(frozen=True)
class Section:
    number: int
    title: str
    paragraphs: list[str]
    muted: bool = False


@dataclass(frozen=True)
class Source:
    id: int
    title: str
    url: str
    domain: str
    accessed: str

    @property
    def linkable(self) -> bool:
        return self.url.lower().startswith(("http://", "https://"))


@dataclass(frozen=True)
class Document:
    title: str
    topic: str
    date: str
    sections: list[Section]
    sources: list[Source]
    analysis: list[Section] = field(default_factory=list)  # H5: filled once the analysis agent exists

    @property
    def meta(self) -> str:
        parts = ["Research report"]
        if self.date:
            parts.append(self.date)
        parts.append(f"{len(self.sources)} source" + ("" if len(self.sources) == 1 else "s"))
        return " · ".join(parts)


def clean(text: Any) -> str:
    """Text without characters that break a file format; Windows line ends become plain ones."""
    return _CONTROL.sub("", str(text or "")).replace("\r\n", "\n").replace("\r", "\n")


def one_line(text: Any) -> str:
    return " ".join(clean(text).split())


def paragraphs(text: Any) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", clean(text)) if p.strip()]


def prepare(report: dict[str, Any], analysis: list[Section] | None = None) -> Document:
    title = one_line(report.get("title")) or one_line(report.get("topic")) or "Research report"
    topic = one_line(report.get("topic"))
    updated = str(report.get("updated_at") or "")
    sections = [
        Section(
            number=int(s.get("index") or n),
            title=one_line(s.get("title")) or f"Section {n}",
            paragraphs=paragraphs(s.get("text")),
            muted=s.get("status") in MUTED,
        )
        for n, s in enumerate(report.get("sections") or [], start=1)
    ]
    sources = [
        Source(
            id=int(s["id"]),
            title=one_line(s.get("title")) or one_line(s.get("domain")) or one_line(s.get("url")),
            url=one_line(s.get("url")),
            domain=one_line(s.get("domain")),
            accessed=one_line(s.get("accessed_at"))[:10],
        )
        for s in report.get("sources") or []
    ]
    return Document(
        title=title,
        topic=topic if topic.lower() != title.lower() else "",
        date=updated[:10] if _DATE.match(updated) else "",
        sections=sections,
        sources=sorted(sources, key=lambda s: s.id),
        analysis=list(analysis or []),
    )


def source_note(source: Source) -> str:
    """What follows a source's title, for example: , example.org, accessed 2026-11-29"""
    note = ""
    if source.domain and source.domain != source.title:
        note += f", {source.domain}"
    if source.accessed:
        note += f", accessed {source.accessed}"
    return note


def filename_for(report: dict[str, Any], fmt: str) -> str:
    """A safe, readable name: the title as plain lower-case words, then the report's date.
    "Japan's hydrogen strategy" -> japans-hydrogen-strategy-2026-11-29.pdf"""
    base = one_line(report.get("title")) or one_line(report.get("topic"))
    ascii_text = unicodedata.normalize("NFKD", base.replace("'", "").replace("’", "")).encode("ascii", "ignore")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.decode().lower()).strip("-")
    if len(slug) > SLUG_MAX:
        slug = slug[:SLUG_MAX].rsplit("-", 1)[0].strip("-")
    updated = str(report.get("updated_at") or "")
    stem = "-".join(part for part in (slug or "report", updated[:10] if _DATE.match(updated) else "") if part)
    return f"{stem}.{fmt}"
