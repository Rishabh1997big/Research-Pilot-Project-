"""MILESTONE 3 — Chunking.

Split a Document into Chunks small enough to embed and retrieve.

You choose the METHOD (fixed-size with overlap, recursive by paragraph/sentence,
markdown-heading aware, semantic ...). The method is picked by name from
`CHUNKING_STRATEGY` in `.env`, so you can add several and switch between them.

Whatever method you use, every chunker must obey these rules (the evaluator
checks them on documents you have never seen):

  1. An empty / whitespace-only document gives `[]`.
  2. No chunk is empty or whitespace-only.
  3. `len(chunk.text) <= chunk_size` (characters) for every chunk.
  4. No text is lost: every word of the document appears in at least one chunk.
  5. `chunk.doc_id == document.id` and `chunk.source == document.source`.
  6. `position` is 0, 1, 2 ... in document order; `id` is unique (e.g. f"{doc_id}:{position}").
  7. Same input -> same output (no randomness).
  8. A smaller `chunk_size` gives more chunks for the same long document.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

from app.chatbot.config import get_settings
from app.chatbot.models import Chunk, Document

_PARAGRAPH_BREAK = r"\n\s*\n"
_LINE_BREAK = r"\n"
_SENTENCE_BREAK = r"(?<=[.!?])\s+"
_WORD_BREAK = r"\s+"

_HEADING_START = r"(?m)^(?=#{1,6}\s)"
_HEADERS = [("#" * level, f"h{level}") for level in range(1, 7)]
_MIN_BODY_ROOM = 50


class Chunker(Protocol):
    def chunk(self, document: Document) -> list[Chunk]:
        """IN: one Document.  OUT: its Chunks, in order."""
        ...


def _splitter(size: int, overlap: int, *breaks: str) -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=overlap,
        separators=[*breaks, ""],
        is_separator_regex=True,
        keep_separator="end",
        strip_whitespace=True,
    )


def _to_chunks(document: Document, pieces: list[str]) -> list[Chunk]:
    return [
        Chunk(id=f"{document.id}:{i}", doc_id=document.id, text=piece, source=document.source, position=i)
        for i, piece in enumerate(pieces)
    ]


class _SizedChunker:
    """Base class: cuts with a LangChain splitter that tries `breaks` from the biggest unit to the smallest."""

    breaks: tuple[str, ...] = ()
    uses_overlap = True

    def __init__(self, chunk_size: int, chunk_overlap: int) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self._splitter = _splitter(chunk_size, chunk_overlap if self.uses_overlap else 0, *self.breaks)

    def _pieces(self, text: str) -> list[str]:
        return self._splitter.split_text(text)

    def chunk(self, document: Document) -> list[Chunk]:
        return _to_chunks(document, self._pieces(document.text))


class FixedSizeChunker(_SizedChunker):
    """Windows of `chunk_size` characters that overlap by `chunk_overlap`, cut at word edges."""

    breaks = (_WORD_BREAK,)


class ParagraphChunker(_SizedChunker):
    """Keeps paragraphs together, packed up to `chunk_size`."""

    breaks = (_PARAGRAPH_BREAK, _WORD_BREAK)


class RecursiveChunker(_SizedChunker):
    """Cuts at paragraph, then line, then sentence, then word boundaries."""

    breaks = (_PARAGRAPH_BREAK, _LINE_BREAK, _SENTENCE_BREAK, _WORD_BREAK)
    uses_overlap = False


class SentenceChunker(_SizedChunker):
    """Packs whole sentences together up to `chunk_size`."""

    breaks = (_SENTENCE_BREAK, _WORD_BREAK)


class HeadingChunker(_SizedChunker):
    """One chunk per `#` section; small neighbouring sections are packed up to `chunk_size`.

    A long section repeats its heading in every piece. Text without headings uses the recursive method.
    """

    breaks = RecursiveChunker.breaks
    uses_overlap = False

    def __init__(self, chunk_size: int, chunk_overlap: int) -> None:
        super().__init__(chunk_size, chunk_overlap)
        self._sections = MarkdownHeaderTextSplitter(_HEADERS, strip_headers=False)

    def _section_pieces(self, section: str) -> list[str]:
        if len(section) <= self.chunk_size:
            return [section]
        heading, _, body = section.partition("\n")
        room = self.chunk_size - len(heading) - 2
        if section.startswith("#") and body.strip() and room >= _MIN_BODY_ROOM:
            body_splitter = _splitter(room, 0, *self.breaks)
            return [f"{heading.strip()}\n\n{part}" for part in body_splitter.split_text(body)]
        return self._splitter.split_text(section)

    def _pieces(self, text: str) -> list[str]:
        if not re.search(_HEADING_START, text):
            return self._splitter.split_text(text)
        sections = [doc.page_content.replace("  \n", "\n").strip() for doc in self._sections.split_text(text)]
        pieces = [piece for section in sections if section for piece in self._section_pieces(section)]
        return self._pack_neighbours(pieces)

    def _pack_neighbours(self, pieces: list[str]) -> list[str]:
        packed: list[str] = []
        for piece in pieces:
            if packed and len(packed[-1]) + 2 + len(piece) <= self.chunk_size:
                packed[-1] = f"{packed[-1]}\n\n{piece}"
            else:
                packed.append(piece)
        return packed


def _split_text(text: str, size: int, overlap: int) -> list[str]:
    return FixedSizeChunker(size, overlap)._pieces(text)


class AutoChunker:
    """Picks a strategy for each document by file extension, then by whether the text has headings."""

    BY_EXTENSION = {
        ".md": "heading",
        ".docx": "heading",
        ".html": "heading",
        ".htm": "heading",
        ".csv": "paragraph",
        ".json": "paragraph",
        ".pdf": "recursive",
        ".txt": "paragraph",
    }

    def __init__(self, chunk_size: int, chunk_overlap: int) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def strategy_for(self, document: Document) -> str:
        name = self.BY_EXTENSION.get(Path(document.source).suffix.lower())
        if name == "heading" and not re.search(_HEADING_START, document.text):
            return "recursive"
        if name is not None:
            return name
        return "heading" if re.search(_HEADING_START, document.text) else "recursive"

    def chunk(self, document: Document) -> list[Chunk]:
        return STRATEGIES[self.strategy_for(document)](self.chunk_size, self.chunk_overlap).chunk(document)


STRATEGIES: dict[str, Callable[[int, int], Chunker]] = {
    "fixed": FixedSizeChunker,
    "paragraph": ParagraphChunker,
    "recursive": RecursiveChunker,
    "sentence": SentenceChunker,
    "heading": HeadingChunker,
    "auto": AutoChunker,
}


def _check_limits(size: int, overlap: int) -> None:
    if size <= 0:
        raise ValueError("chunk_size must be greater than 0")
    if not 0 <= overlap < size:
        raise ValueError("chunk_overlap must be at least 0 and smaller than chunk_size")


def get_chunker(
    strategy: str | None = None,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> Chunker:
    """Return the chunker for `strategy` (default: settings.chunking_strategy).

    IN:  strategy name, max chunk size in characters, overlap in characters.
         Any argument left as None falls back to `app.config.get_settings()`.
    OUT: an object with a `.chunk(document) -> list[Chunk]` method.
    """
    settings = get_settings()
    name = (strategy if strategy is not None else settings.chunking_strategy).lower()
    size = chunk_size if chunk_size is not None else settings.chunk_size
    overlap = chunk_overlap if chunk_overlap is not None else settings.chunk_overlap
    if name not in STRATEGIES:
        raise ValueError(f"Unknown chunking strategy {name!r}. Available: {', '.join(sorted(STRATEGIES))}")
    _check_limits(size, overlap)
    return STRATEGIES[name](size, overlap)
