"""Report ingestion (RAGBOT_TASKS.md T5): a Report -> chunks per section -> vectors -> the store.

    ingest_report(report, ...)          the whole report (first time, and after every change: always safe to repeat)
    replace_section(report, sid, ...)   one section only, when citation numbers did not change
    delete_report(report_id, ...)       remove its chunks (and its registry entry)
    report_chunk_count(report_id, ...)  how many chunks the store holds for it

Every chunk carries where it came from (metadata keys below), so answers can cite the section and the source links:

    kind="report", report_id, report_title, section_id, section_title, section_index,
    source_ids, source_urls, source_titles   the [n] citations found in THIS chunk, resolved to the report's sources
    unknown_source_ids                       markers with no matching source (logged, never fatal)
    inherited_sources                        True when the chunk had no marker and took its neighbour's sources
    ingested_at

Safety rules:
  - Everything is chunked and embedded BEFORE anything is deleted, so a failure (e.g. the embedder is down) leaves the
    previous copy of the report untouched.
  - Section document ids are f"{report_id}:{section_id}", so `store.delete_document` replaces exactly one section.
  - Ingests are serialised with one lock (Chroma does not like parallel writers).
  - The text stored is the section text as written; only the text EMBEDDED gets the section title in front
    ("Government policy: It grew 12% ..."), so a chunk like "It grew 12%" still matches questions about its section.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from langsmith import traceable

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import _embed
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.kb.schema import Report, ReportSection, ReportValidationError, cited_source_ids, validate_report
from app.chatbot.models import Chunk, Document
from app.chatbot.vectordb.chunking import Chunker, get_chunker
from app.chatbot.vectordb.embeddings import Embedder
from app.chatbot.vectordb.store import VectorStore

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_PARAGRAPH_BREAK = re.compile(r"\n\s*\n")


@dataclass
class IngestResult:
    report_id: str
    sections: int
    chunks: int
    replaced_sections: int  # sections that already had chunks in the store before this call


def report_chunker() -> Chunker:
    """The chunker for report sections (REPORT_CHUNK_STRATEGY / _SIZE / _OVERLAP in .env)."""
    settings = get_settings()
    return get_chunker(settings.report_chunk_strategy, settings.report_chunk_size, settings.report_chunk_overlap)


def section_doc_id(report_id: str, section_id: str) -> str:
    return f"{report_id}:{section_id}"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _paragraph_spans(text: str, pieces: list[str]) -> list[set[int] | None]:
    """For each chunk, the paragraph numbers it covers (None if its text could not be located in the section)."""
    breaks = [m.start() for m in _PARAGRAPH_BREAK.finditer(text)]

    def paragraph_at(offset: int) -> int:
        return sum(1 for b in breaks if b < offset)

    spans: list[set[int] | None] = []
    cursor = 0
    for piece in pieces:
        start = text.find(piece, cursor)
        if start < 0:
            start = text.find(piece)
        if start < 0:
            spans.append(None)
            continue
        end = start + len(piece)
        spans.append(set(range(paragraph_at(start), paragraph_at(end - 1) + 1)))
        cursor = start + 1
    return spans


def _sources_for(ids: list[int], report: Report) -> tuple[list[int], list[str], list[str], list[int]]:
    by_id = report.source_by_id()
    known = [i for i in ids if i in by_id]
    unknown = [i for i in ids if i not in by_id]
    return known, [by_id[i].url for i in known], [by_id[i].title or by_id[i].url for i in known], unknown


def build_section_chunks(report: Report, section: ReportSection, chunker: Chunker, ingested_at: str) -> list[Chunk]:
    """Chunk one section and attach the metadata described in the module docstring."""
    document = Document(
        id=section_doc_id(report.report_id, section.section_id),
        text=section.text,
        source=f"Section {section.index}: {section.title}",
    )
    chunks = chunker.chunk(document)
    spans = _paragraph_spans(section.text, [c.text for c in chunks])
    found: list[list[int]] = []
    for chunk in chunks:
        known, urls, titles, unknown = _sources_for(cited_source_ids(chunk.text), report)
        if unknown:
            logger.warning(
                "Report %s section %s cites missing source(s) %s", report.report_id, section.section_id, unknown
            )
        found.append(known)
        chunk.metadata = {
            "kind": "report",
            "report_id": report.report_id,
            "report_title": report.title,
            "section_id": section.section_id,
            "section_title": section.title,
            "section_index": section.index,
            "source_ids": known,
            "source_urls": urls,
            "source_titles": titles,
            "unknown_source_ids": unknown,
            "inherited_sources": False,
            "ingested_at": ingested_at,
        }
    _inherit_sources(chunks, spans, found)
    return chunks


def _inherit_sources(chunks: list[Chunk], spans: list[set[int] | None], found: list[list[int]]) -> None:
    """A chunk with no citation of its own takes the sources of the nearest chunk in the SAME paragraph (previous
    first, then next). A section with no citations at all (e.g. "No reliable information found") stays empty."""
    for i, chunk in enumerate(chunks):
        own_span = spans[i]
        if found[i] or own_span is None:
            continue
        for j in (i - 1, i + 1):
            neighbour_span = spans[j] if 0 <= j < len(chunks) else None
            if neighbour_span is None or not found[j] or not (own_span & neighbour_span):
                continue
            donor = chunks[j].metadata
            chunk.metadata.update(
                source_ids=list(donor["source_ids"]),
                source_urls=list(donor["source_urls"]),
                source_titles=list(donor["source_titles"]),
                inherited_sources=True,
            )
            break


def _embedding_text(chunk: Chunk) -> str:
    return f"{chunk.metadata['section_title']}: {chunk.text}"


def _section_has_chunks(store: VectorStore, report_id: str, section_id: str) -> bool:
    return store.count({"report_id": report_id, "section_id": section_id}) > 0


def _ingest_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    report: Report = inputs["report"]
    return {"report_id": report.report_id, "sections": len(report.sections), "section_id": inputs.get("section_id")}


@traceable(
    run_type="chain",
    name="ingest_report",
    tags=["ingest", "report"],
    process_inputs=_ingest_inputs,
    process_outputs=lambda r: vars(r) if isinstance(r, IngestResult) else {},
)
def ingest_report(
    report: Report,
    *,
    chunker: Chunker | None = None,
    embedder: Embedder,
    store: VectorStore,
    registry: ReportRegistry | None = None,
) -> IngestResult:
    """Store the WHOLE report, replacing any earlier copy (no duplicates; sections removed since are dropped too)."""
    validate_report(report)
    chunker = chunker or report_chunker()
    with _LOCK:
        ingested_at = _now()
        chunks = [c for s in report.sections for c in build_section_chunks(report, s, chunker, ingested_at)]
        vectors = _embed([_embedding_text(c) for c in chunks], embedder)  # may raise: nothing deleted yet
        replaced = sum(1 for s in report.sections if _section_has_chunks(store, report.report_id, s.section_id))
        if store.count({"report_id": report.report_id}):
            store.delete_where({"report_id": report.report_id})  # type: ignore[attr-defined]
        if chunks:
            store.add(chunks, vectors)
        if registry is not None:
            registry.save(report, chunk_count=len(chunks), ingested_at=ingested_at)
    return IngestResult(report.report_id, len(report.sections), len(chunks), replaced)


@traceable(
    run_type="chain",
    name="replace_report_section",
    tags=["ingest", "report"],
    process_inputs=_ingest_inputs,
    process_outputs=lambda r: vars(r) if isinstance(r, IngestResult) else {},
)
def replace_section(
    report: Report,
    section_id: str,
    *,
    chunker: Chunker | None = None,
    embedder: Embedder,
    store: VectorStore,
    registry: ReportRegistry | None = None,
) -> IngestResult:
    """Re-store ONE section of `report` (new or changed); every other section's chunks are left exactly as they are.

    Only safe when citation numbers did not change elsewhere; otherwise ingest the whole report."""
    validate_report(report)
    section = report.section(section_id)
    if section is None:
        raise ReportValidationError([f"section {section_id!r} is not in report {report.report_id!r}"])
    chunker = chunker or report_chunker()
    with _LOCK:
        ingested_at = _now()
        chunks = build_section_chunks(report, section, chunker, ingested_at)
        vectors = _embed([_embedding_text(c) for c in chunks], embedder)  # may raise: nothing deleted yet
        replaced = 1 if _section_has_chunks(store, report.report_id, section_id) else 0
        store.delete_document(section_doc_id(report.report_id, section_id))
        if chunks:
            store.add(chunks, vectors)
        if registry is not None:
            total = store.count({"report_id": report.report_id})
            registry.save(report, chunk_count=total, ingested_at=ingested_at)
    return IngestResult(report.report_id, 1, len(chunks), replaced)


def delete_report(report_id: str, *, store: VectorStore, registry: ReportRegistry | None = None) -> int:
    """Remove the report's chunks and its registry entry. Unknown reports return 0, never raise."""
    with _LOCK:
        removed = 0
        if store.count({"report_id": report_id}):
            removed = int(store.delete_where({"report_id": report_id}))  # type: ignore[attr-defined]
        if registry is not None and registry.exists(report_id):
            registry.delete(report_id)
    return removed


def report_chunk_count(report_id: str, store: VectorStore) -> int:
    return store.count({"report_id": report_id})
