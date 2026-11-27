"""File loaders: turn any supported file into plain text the chunkers can work with.

Every loader returns ONE string. Where the file has structure we keep it in Markdown form, so the chunkers
(especially "heading") can use it:
  - Word and HTML headings become `#`, `##` ... lines.
  - Tables, CSV rows and JSON records become one self-contained paragraph each (blank line between them).
  - PDF pages are joined with blank lines.
A loader raises ValueError when a file is broken or has no readable text (for example a scanned PDF).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

_FIELD_GLUE = "; "
_SKIPPED_TAGS = {"title", "script", "style", "nav", "footer", "header", "noscript", "svg", "form"}
_BLOCK_TAGS = {"p", "div", "section", "article", "blockquote", "pre", "br", "ul", "ol", "table"}


def _clean(text: str) -> str:
    text = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _need_text(text: str, name: str) -> str:
    if not text.strip():
        raise ValueError(f"No readable text found in {name} (is it a scanned image or an empty file?)")
    return text


def _looks_binary(text: str) -> bool:
    odd = sum(1 for ch in text if ch == "\ufffd" or (not ch.isprintable() and ch not in "\n\r\t\f"))
    return "\x00" in text or odd > max(10, len(text) * 0.05)


def _read_text(path: Path, encoding: str = "utf-8") -> str:
    """Read a text file; a legacy single-byte text file (cp1252) is accepted, a real binary file is refused."""
    text = path.read_text(encoding=encoding, errors="replace")
    if not _looks_binary(text):
        return text
    legacy = path.read_bytes().decode("cp1252", errors="replace")
    if _looks_binary(legacy):
        raise ValueError(f"{path.name} looks like a binary file, not text")
    return legacy


def load_plain(path: Path) -> str:
    """.md and .txt: read as UTF-8 (or a legacy single-byte encoding); a blank file is refused."""
    return _need_text(_read_text(path), path.name)


def pdf_pages(path: Path) -> list[str]:
    """.pdf: the cleaned text of each page, in order (an empty page gives an empty string)."""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise ValueError(f"{path.name} is password protected")
        return [_clean((page.extract_text() or "").strip()) for page in reader.pages]
    except PyPdfError as exc:
        raise ValueError(f"Could not read {path.name}: {exc}") from exc


def load_pdf(path: Path) -> str:
    """.pdf: the text of each page, pages separated by a blank line."""
    pages = pdf_pages(path)
    return _clean(_need_text("\n\n".join(p for p in pages if p), path.name))


def _table_rows(table: Any) -> str:
    rows = [" | ".join(cell.text.strip() for cell in row.cells) for row in table.rows]
    return "\n".join(row for row in rows if row.strip(" |"))


def load_docx(path: Path) -> str:
    """.docx: paragraphs in order, Word headings turned into Markdown `#` headings, tables as ' | ' rows."""
    from docx import Document as WordDocument
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        document = WordDocument(str(path))
    except Exception as exc:
        raise ValueError(f"Could not read {path.name}: {exc}") from exc
    blocks: list[str] = []
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            blocks.append(_table_rows(item))
        elif isinstance(item, Paragraph) and item.text.strip():
            style = (item.style.name if item.style is not None else "") or ""
            match = re.match(r"Heading (\d)", style)
            if match:
                blocks.append(f"{'#' * min(int(match.group(1)), 6)} {item.text.strip()}")
            elif style == "Title":
                blocks.append(f"# {item.text.strip()}")
            elif style.startswith("List"):
                blocks.append(f"- {item.text.strip()}")
            else:
                blocks.append(item.text.strip())
    return _clean(_need_text("\n\n".join(b for b in blocks if b), path.name))


class _HtmlToText(HTMLParser):
    """Collects visible text; h1-h6 become Markdown headings, list items become '- ', table rows use ' | '."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0
        self._in_cell = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip += 1
        elif self._skip:
            return
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "tr":
            self.out.append("\n")
            self._in_cell = False
        elif tag in ("td", "th"):
            self.out.append(" | " if self._in_cell else "")
            self._in_cell = True
        elif tag in _BLOCK_TAGS:
            self.out.append("\n")
            self._in_cell = False

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skip = max(0, self._skip - 1)
        elif self._skip:
            return
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n")
        elif tag in ("td", "th", "li", "tr"):
            return
        elif tag in _BLOCK_TAGS:
            self.out.append("\n")
            self._in_cell = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.out.append(re.sub(r"\s+", " ", data))


def load_html(path: Path) -> str:
    """.html / .htm: the visible text, with headings kept as Markdown `#` lines."""
    parser = _HtmlToText()
    parser.feed(_read_text(path))
    text = "".join(parser.out)
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    return _clean(_need_text(text, path.name))


def _record(fields: list[tuple[str, Any]]) -> str:
    return _FIELD_GLUE.join(f"{key}: {value}" for key, value in fields if str(value).strip())


def load_csv(path: Path) -> str:
    """.csv: one paragraph per row, 'column: value; column: value', so every row makes sense on its own."""
    raw = _read_text(path, "utf-8-sig")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [row for row in csv.reader(io.StringIO(raw), dialect) if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        return _clean(_need_text("\n".join(", ".join(r) for r in rows), path.name))
    header = [h.strip() or f"column{i + 1}" for i, h in enumerate(rows[0])]
    records = [_record(list(zip(header, (c.strip() for c in row), strict=False))) for row in rows[1:]]
    return _clean(_need_text("\n\n".join(r for r in records if r), path.name))


def _flatten(value: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Nested JSON as flat (path, value) pairs: {"a": {"b": 1}} -> [("a.b", 1)]."""
    if isinstance(value, dict):
        paths = [(f"{prefix}.{key}" if prefix else str(key), item) for key, item in value.items()]
        return [pair for path, item in paths for pair in _flatten(item, path)]
    if isinstance(value, list):
        return [pair for i, item in enumerate(value) for pair in _flatten(item, f"{prefix}[{i}]")]
    return [(prefix or "value", value)]


def load_json(path: Path) -> str:
    """.json: a list of records becomes one paragraph per record; any other JSON becomes 'path: value' lines."""
    try:
        data = json.loads(_read_text(path, "utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not read {path.name}: {exc}") from exc
    if isinstance(data, dict) and len(data) == 1 and isinstance(next(iter(data.values())), list):
        data = next(iter(data.values()))
    if isinstance(data, list):
        text = "\n\n".join(_record(_flatten(item)) for item in data)
    else:
        text = "\n".join(f"{key}: {value}" for key, value in _flatten(data) if str(value).strip())
    return _clean(_need_text(text, path.name))


LOADERS: dict[str, Callable[[Path], str]] = {
    ".md": load_plain,
    ".txt": load_plain,
    ".pdf": load_pdf,
    ".docx": load_docx,
    ".html": load_html,
    ".htm": load_html,
    ".csv": load_csv,
    ".json": load_json,
}

SUPPORTED_SUFFIXES: tuple[str, ...] = tuple(LOADERS)
