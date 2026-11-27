"""T09 (Deepanshu): chunk the report by section, embed the chunks with BGE-small and store them in Chroma.

    from app.kb.ingest import ingest_report, search_report

    ingest_report(report)                                              # the whole exported report (a dict or Report)
    search_report("a1b2c3d4e5f6", "Which companies lead the market?", k=4)   # nearest chunks, for checks and T14

Input is the research agent's exported report JSON (app.kb.schema.Report, the frozen contract): sections with
numeric citation markers [1], [2][3], and a sources list whose ids are those numbers. The research agent delivers the
WHOLE report after the first completion and after every change request (citation numbers can be renumbered), and
re-delivering the same report_id replaces the old report.

How a report is stored:
- One Chroma collection per report ("report-<report_id>"), with cosine distance.
- A chunk is one or more whole paragraphs of one section, at most CHUNK_CHARS long. A chunk never mixes two
  sections, so every answer can name its section. A paragraph longer than that is split at sentence ends.
- The embedded text starts with the section title, so a chunk like "Blinkit leads with 46%..." is still found by
  "Who leads quick commerce?".
- Metadata per chunk: section_id, section_title, section_index (1, 2... in report order), chunk_index, and the
  source_ids (the [n] numbers) and urls the chunk cites. A chunk without citations has no source keys, because Chroma
  rejects empty lists.
- An ingest first deletes the old chunks of the sections it stores; a full ingest also deletes the chunks of
  sections that are no longer in the report.

Embeddings run locally with fastembed (ONNX, no API key). The model is downloaded once into data/models. Chroma's
anonymous usage telemetry is switched off.
"""

import hashlib
import logging
import re
import threading
from collections.abc import Iterable
from typing import Any, TypedDict

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.config import Settings, settings
from app.kb.schema import Report

logger = logging.getLogger(__name__)

CHUNK_CHARS = 900  # about 200 tokens: small enough to retrieve precisely, big enough to hold a whole claim
# BAAI's recommended instruction for short retrieval queries to bge-*-v1.5 models; passages get no prefix.
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
MARKER = re.compile(r"\[(\d+)\]")
MAX_COLLECTION_NAME = 63  # Chroma's limit


class Chunk(TypedDict):
    id: str
    text: str  # what is embedded and returned: "<section title>\n<paragraphs>"
    metadata: dict


class SearchHit(TypedDict):
    text: str
    metadata: dict
    distance: float  # cosine distance: 0 is identical, higher is less similar


# ---- chunking ----


def as_report(report: Report | dict[str, Any]) -> Report:
    return report if isinstance(report, Report) else Report.model_validate(report)


def chunk_report(report: Report | dict[str, Any], section_ids: Iterable[str] | None = None) -> list[Chunk]:
    """Chunks of the given sections (every section when None), in report order."""
    report = as_report(report)
    wanted = set(section_ids) if section_ids is not None else None
    urls = {source.id: source.url for source in report.sources}
    chunks: list[Chunk] = []
    for section in sorted(report.sections, key=lambda s: s.index):
        if wanted is not None and section.section_id not in wanted:
            continue
        for index, text in enumerate(split_draft(section.text)):
            metadata: dict = {
                "section_id": section.section_id,
                "section_title": section.title,
                "section_index": section.index,
                "chunk_index": index,
            }
            cited = [n for n in dict.fromkeys(int(m) for m in MARKER.findall(text)) if n in urls]
            if cited:
                metadata["source_ids"] = cited
                metadata["urls"] = [urls[n] for n in cited]
            chunks.append(
                {"id": f"{section.section_id}-{index}", "text": f"{section.title}\n{text}", "metadata": metadata}
            )
    return chunks


def split_draft(draft: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Whole paragraphs (blank-line separated) joined up to max_chars; a longer paragraph is split at sentence ends."""
    pieces: list[str] = []
    for paragraph in (" ".join(p.split()) for p in re.split(r"\n\s*\n", draft)):
        if not paragraph:
            continue
        pieces.extend([paragraph] if len(paragraph) <= max_chars else _split_sentences(paragraph, max_chars))

    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + 2 + len(piece) > max_chars:
            chunks.append(current)
            current = piece
        else:
            current = f"{current}\n\n{piece}" if current else piece
    if current:
        chunks.append(current)
    return chunks


def _split_sentences(paragraph: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for sentence in SENTENCE_END.split(paragraph):
        if current and len(current) + 1 + len(sentence) > max_chars:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}" if current else sentence
    if current:
        pieces.append(current)
    return pieces


# ---- storing and searching ----


def ingest_report(
    report: Report | dict[str, Any],
    section_ids: Iterable[str] | None = None,
    client: chromadb.api.ClientAPI | None = None,
    embedder: "Embedder | None" = None,
) -> int:
    """Embed and store the report's chunks (only `section_ids` when given). Returns the number of chunks stored.

    A report that does not match the contract raises pydantic.ValidationError before anything is changed."""
    report = as_report(report)
    collection = _collection(report.report_id, client)
    in_report = {s.section_id for s in report.sections}
    sections = set(section_ids) if section_ids is not None else set(in_report)
    if section_ids is None:
        # Sections removed from the report since the last delivery
        existing = {m["section_id"] for m in collection.get(include=["metadatas"])["metadatas"] or []}
        sections |= existing - in_report
    for section_id in sections:
        collection.delete(where={"section_id": section_id})

    chunks = chunk_report(report, section_ids)
    if chunks:
        embeddings = (embedder or default_embedder()).embed_passages([c["text"] for c in chunks])
        collection.add(
            ids=[c["id"] for c in chunks],
            documents=[c["text"] for c in chunks],
            metadatas=[c["metadata"] for c in chunks],
            embeddings=embeddings,
        )
    logger.info("Ingested %d chunks into %s", len(chunks), collection.name)
    return len(chunks)


def search_report(
    report_id: str,
    question: str,
    k: int = 4,
    client: chromadb.api.ClientAPI | None = None,
    embedder: "Embedder | None" = None,
) -> list[SearchHit]:
    """The k chunks nearest to the question, nearest first."""
    collection = _collection(report_id, client)
    if collection.count() == 0:
        return []
    result = collection.query(
        query_embeddings=[(embedder or default_embedder()).embed_query(question)],
        n_results=min(k, collection.count()),
        include=["documents", "metadatas", "distances"],
    )
    return [
        {"text": text, "metadata": metadata, "distance": distance}
        for text, metadata, distance in zip(
            result["documents"][0], result["metadatas"][0], result["distances"][0], strict=True
        )
    ]


def collection_name(report_id: str) -> str:
    """A valid Chroma collection name for the report: letters, digits, ".", "_" and "-", at most 63 characters.

    The contract allows report ids of up to 64 characters, longer than fits after "report-". A long id is cut and
    ends with a hash of the full id, so two long ids that share their start still get different collections."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", report_id).strip("-._")
    name = f"report-{cleaned or 'unnamed'}"
    if len(name) <= MAX_COLLECTION_NAME:
        return name
    digest = hashlib.sha256(report_id.encode()).hexdigest()[:10]
    return f"{name[: MAX_COLLECTION_NAME - 11].rstrip('-._')}-{digest}"


def chroma_client(cfg: Settings | None = None) -> chromadb.api.ClientAPI:
    cfg = cfg or settings
    return chromadb.PersistentClient(path=str(cfg.chroma_dir), settings=ChromaSettings(anonymized_telemetry=False))


def _collection(report_id: str, client: chromadb.api.ClientAPI | None):
    return (client or chroma_client()).get_or_create_collection(
        collection_name(report_id), metadata={"hnsw:space": "cosine"}
    )


# ---- embeddings ----


class Embedder:
    """BGE-small through fastembed. Loaded once, on first use."""

    def __init__(self, model_name: str, cache_dir: str) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self._model.passage_embed(texts)]

    def embed_query(self, question: str) -> list[float]:
        return next(iter(self._model.query_embed(QUERY_INSTRUCTION + question))).tolist()


_embedder: Embedder | None = None
_embedder_lock = threading.Lock()


def default_embedder() -> Embedder:
    global _embedder
    with _embedder_lock:
        if _embedder is None:
            _embedder = Embedder(settings.embedding_model, str(settings.embedding_cache_dir))
        return _embedder
