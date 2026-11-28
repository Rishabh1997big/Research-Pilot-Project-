"""MILESTONE 6 — Ingestion: file -> Document -> Chunks -> vectors -> store.

Used in two places:
  - `uv run python -m app.ingest` indexes everything in data/documents/ (add --prune to also forget deleted files).
  - The upload endpoint (app/api/documents.py) indexes one uploaded file.

Rules the evaluator checks (with its own chunker/embedder/store):
  - `load_document` supports the types in `app/ingest/loaders.py` (.md .txt .pdf .docx .html .htm .csv .json);
    anything else raises ValueError.
  - `Document.id` is stable for the same file name (re-loading gives the same id).
  - `ingest_file` returns the number of chunks stored, and the store grows by that much.
  - Ingesting the same file twice does NOT create duplicates
    (hint: `store.delete_document(doc.id)` before adding).
  - `ingest_directory` ingests every supported file and returns the total chunk count.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree

from app.chatbot.ingest.loaders import (
    LOADERS,
    SUPPORTED_SUFFIXES,
    pdf_pages,
)
from app.chatbot.models import Chunk, Document
from app.chatbot.vectordb.chunking import Chunker
from app.chatbot.vectordb.embeddings import Embedder
from app.chatbot.vectordb.store import VectorStore

logger = logging.getLogger(__name__)

_MATCH_CHARS = 60


def document_id(name: str) -> str:
    """The id a file name always gets (same name -> same id)."""
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:16]


def _file_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    return {"file": Path(inputs["path"]).name}


def _strategy_name(chunker: Chunker, document: Document) -> str:
    pick = getattr(chunker, "strategy_for", None)
    return str(pick(document)) if pick is not None else type(chunker).__name__


@traceable(
    run_type="parser",
    name="load_document",
    process_inputs=_file_inputs,
    process_outputs=lambda doc: {"source": doc.source, "chars": len(doc.text)} if doc else {},
)
def load_document(path: Path) -> Document:
    """IN: path to a supported file (see loaders.py).  OUT: Document(id, text, source=file name, metadata)."""
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(f"Unsupported file type {path.suffix!r}. Supported: {', '.join(SUPPORTED_SUFFIXES)}")
    text = LOADERS[path.suffix.lower()](path)
    doc_id = document_id(path.name)
    metadata = {
        "path": str(path),
        "file_type": path.suffix.lower(),
        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
    }
    return Document(id=doc_id, text=text, source=path.name, metadata=metadata)


@traceable(
    run_type="chain",
    name="chunk_document",
    process_inputs=lambda i: {"source": i["document"].source, "chars": len(i["document"].text)},
    process_outputs=lambda chunks: (
        {"chunks": len(chunks), "avg_chars": sum(len(c.text) for c in chunks) // max(len(chunks), 1)} if chunks else {}
    ),
)
def _chunk(document: Document, chunker: Chunker) -> list[Chunk]:
    run = get_current_run_tree()
    if run is not None:
        run.add_metadata(
            {"strategy": _strategy_name(chunker, document), "file_type": Path(document.source).suffix.lower()}
        )
    return chunker.chunk(document)


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _add_page_numbers(chunks: list[Chunk], path: Path) -> None:
    """PDF only: set `page` on each chunk (and `page_end` if it ends on a later page). Not found = no page."""
    pages = [_squash(p) for p in pdf_pages(path)]

    def find(snippet: str) -> int | None:
        snippet = _squash(snippet)
        return next((n for n, page in enumerate(pages, 1) if snippet and snippet in page), None)

    for chunk in chunks:
        lines = [line for line in chunk.text.splitlines() if line.strip()]
        if not lines:
            continue
        start, end = find(lines[0][:_MATCH_CHARS]), find(lines[-1][-_MATCH_CHARS:])
        if start is None:
            continue
        chunk.metadata["page"] = start
        if end is not None and end != start:
            chunk.metadata["page_end"] = end


@traceable(
    run_type="embedding",
    name="embed_chunks",
    process_inputs=lambda i: {"chunks": len(i["texts"])},
    process_outputs=lambda vectors: {"vectors": len(vectors)} if vectors is not None else {},
)
def _embed(texts: list[str], embedder: Embedder) -> list[list[float]]:
    return embedder.embed_documents(texts)


@traceable(
    run_type="chain",
    name="ingest_file",
    tags=["ingest"],
    process_inputs=_file_inputs,
    process_outputs=lambda count: {"chunks_stored": count},
)
def ingest_file(path: Path, *, chunker: Chunker, embedder: Embedder, store: VectorStore) -> int:
    """IN: one file plus the components to use.  OUT: number of chunks stored.

    Embeds before deleting the old copy, so a failed embedding leaves the old copy in place.
    """
    document = load_document(path)
    chunks = _chunk(document, chunker)
    provenance = {
        **document.metadata,
        "strategy": _strategy_name(chunker, document),
        "ingested_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    provenance.pop("path", None)
    for chunk in chunks:
        chunk.metadata = {**chunk.metadata, **provenance}
    if document.metadata.get("file_type") == ".pdf":
        _add_page_numbers(chunks, path)
    vectors = _embed([chunk.text for chunk in chunks], embedder)
    store.delete_document(document.id)
    if chunks:
        store.add(chunks, vectors)
    logger.info("Indexed %s: %d chunks (%s)", document.source, len(chunks), provenance["strategy"])
    return len(chunks)


@dataclass
class IngestReport:
    """What a folder run did: the chunk total, the files that worked, and the files skipped (with the reason)."""

    chunks: int = 0
    indexed: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


@traceable(
    run_type="chain",
    name="ingest_directory",
    tags=["ingest"],
    process_inputs=lambda i: {"directory": str(i["directory"])},
    process_outputs=lambda report: (
        {
            "chunks_stored": report.chunks,
            "files_indexed": len(report.indexed),
            "files_failed": len(report.failed),
        }
        if report
        else {}
    ),
)
def ingest_directory_report(
    directory: Path, *, chunker: Chunker, embedder: Embedder, store: VectorStore
) -> IngestReport:
    """Ingest every supported file in name order. A file that cannot be read is skipped, logged and reported."""
    report = IngestReport()
    if not directory.is_dir():
        return report
    files = sorted(p for p in directory.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES)
    for file in files:
        try:
            count = ingest_file(file, chunker=chunker, embedder=embedder, store=store)
        except (ValueError, OSError) as exc:
            report.failed[file.name] = str(exc)
            logger.warning("Skipped %s: %s", file.name, exc)
            continue
        report.chunks += count
        report.indexed.append(file.name)
    logger.info(
        "Ingestion finished: %d files indexed (%d chunks), %d skipped",
        len(report.indexed),
        report.chunks,
        len(report.failed),
    )
    return report


def ingest_directory(directory: Path, *, chunker: Chunker, embedder: Embedder, store: VectorStore) -> int:
    """IN: a folder.  OUT: total chunks stored across all supported files (sorted by name)."""
    return ingest_directory_report(directory, chunker=chunker, embedder=embedder, store=store).chunks


@traceable(
    run_type="chain",
    name="prune_directory",
    tags=["ingest"],
    process_inputs=lambda i: {"directory": str(i["directory"])},
    process_outputs=lambda removed: {"documents_removed": removed},
)
def prune_directory(directory: Path, *, store: VectorStore) -> int:
    """Remove from the store every document whose file is no longer in `directory`.  OUT: how many were removed."""
    all_chunks = getattr(store, "all_chunks", None)
    if all_chunks is None:
        return 0
    on_disk = (
        {document_id(p.name) for p in directory.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES}
        if directory.is_dir()
        else set()
    )
    # Report chunks (saved by the research agent, not from a file in `directory`) share the collection: never prune
    # them, or one prune wipes every report from the knowledge base.
    stale = {c.doc_id for c in all_chunks() if (c.metadata or {}).get("kind") != "report"} - on_disk
    for doc_id in sorted(stale):
        store.delete_document(doc_id)
    return len(stale)
