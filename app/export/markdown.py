"""H3: a report as Markdown. The [n] citations stay as written; the source list keeps the same numbers."""

from __future__ import annotations

import re

from app.export.common import Document, Section, Source, source_note

_HTML_START = re.compile(r"<(?=[A-Za-z/!?])")  # "<b>" would be read as HTML; "<5%" is fine
_BLOCK_START = re.compile(r"^(#|>|=+\s*$|-{3,}\s*$)")  # would become a heading, quote or rule


def _text(text: str) -> str:
    return _HTML_START.sub("&lt;", text)


def _paragraph(text: str) -> str:
    text = _text(text)
    return "\\" + text if _BLOCK_START.match(text) else text


def _link_text(text: str) -> str:
    return _text(text).replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def _source(source: Source) -> str:
    if source.linkable:
        url = source.url.replace(" ", "%20").replace("<", "%3C").replace(">", "%3E")
        name = f"[{_link_text(source.title)}](<{url}>)"
    else:
        name = _text(source.title)
    return f"- [{source.id}] {name}{_text(source_note(source))}"


def _sections(heading: str | None, sections: list[Section]) -> list[str]:
    lines = [f"## {heading}", ""] if heading else []
    level = "###" if heading else "##"
    for section in sections:
        lines += [f"{level} {section.number}. {_text(section.title)}", ""]
        for paragraph in section.paragraphs:
            text = _paragraph(paragraph)
            lines += [f"*{text}*" if section.muted and "*" not in text else text, ""]
    return lines


def to_markdown(doc: Document) -> bytes:
    lines = [f"# {_text(doc.title)}", ""]
    if doc.topic:
        lines += [f"Topic: {_text(doc.topic)}", ""]
    lines += [f"_{doc.meta}_", ""]
    lines += _sections(None, doc.sections)
    if doc.analysis:
        lines += _sections("Analysis", doc.analysis)
    if doc.sources:
        lines += ["## Sources", ""] + [_source(source) for source in doc.sources] + [""]
    lines += ["---", "", "Made with ResearchPilot.", ""]
    return "\n".join(lines).encode("utf-8")
