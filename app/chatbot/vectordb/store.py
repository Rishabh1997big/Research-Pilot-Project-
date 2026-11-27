"""MILESTONE 5 — Vector store.

Store chunk vectors on disk and find the nearest ones to a query vector.

Use any backend: Chroma, FAISS, LanceDB, Qdrant (local mode) ... or your own
NumPy + JSON file. Add the package with `uv add <pkg>`. Data must live under
`persist_dir` (default: settings.vector_dir) — never a hard-coded path.

Two backends are available, picked by name through `VECTOR_STORE` in `.env`: "chroma" (LangChain's Chroma
integration, the default) and "json" (one JSON file + NumPy, the simplest possible store).

Rules the evaluator checks:
  - `search(v, k)` returns at most k hits, best first (scores descending).
  - Searching with a stored chunk's own vector returns that chunk first.
  - `add` with an existing chunk id REPLACES it (no duplicates).
  - A new store opened on the same `persist_dir` sees the same data.
  - `delete_document(doc_id)` removes all chunks of that document.
  - Searching an empty store returns [].
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from chromadb.config import Settings as ChromaSettings
from langchain_chroma import Chroma
from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree

from app.chatbot.config import get_settings
from app.chatbot.models import Chunk, RetrievedChunk

logger = logging.getLogger(__name__)

STORE_FILE = "vectors.json"
COLLECTION = "chunks"
CHROMA_DB_FILE = "chroma.sqlite3"
MAX_BATCH = 5000
_CLIENT_LOCK = threading.Lock()

# --- Metadata filters (RAGBOT_TASKS.md T3) ---------------------------------------------------------------------------
# A filter is {key: exact value}, all keys AND-ed, e.g. {"report_id": "r1"} or {"report_id": "r1", "section_id": "s2"}.
# Only these keys can be filtered on, so the JSON and Chroma backends always behave the same. In Chroma, report_id and
# section_id are stored as top-level metadata (PROMOTED_KEYS) so they can be filtered; doc_id and source already are.
FILTER_KEYS = ("report_id", "section_id", "doc_id", "source")
PROMOTED_KEYS = ("report_id", "section_id")
Filters = dict[str, str]


def check_filters(filters: Filters | None) -> Filters | None:
    """The filters to apply (None or {} = no filter). Raises ValueError for an unknown key or a non-text value."""
    if not filters:
        return None
    for key, value in filters.items():
        if key not in FILTER_KEYS:
            raise ValueError(f"Cannot filter on {key!r}. Allowed: {', '.join(FILTER_KEYS)}")
        if not isinstance(value, str):
            raise ValueError(f"Filter value for {key!r} must be text, got {type(value).__name__}")
    return dict(filters)


def chunk_matches(chunk: Chunk, filters: Filters) -> bool:
    """True if `chunk` has every key/value in `filters` (doc_id and source are chunk fields, the rest metadata)."""
    for key, value in filters.items():
        actual = chunk.doc_id if key == "doc_id" else chunk.source if key == "source" else chunk.metadata.get(key)
        if actual != value:
            return False
    return True


def _where(filters: Filters) -> dict[str, Any]:
    """A Chroma `where` clause: one key as is, several keys inside {"$and": [...]}."""
    if len(filters) == 1:
        return dict(filters)
    return {"$and": [{key: value} for key, value in filters.items()]}


class VectorStore(Protocol):
    """The store contract. `filters` (T3) is optional everywhere; callers pass it ONLY when they have one, so stores
    written against the original two-argument `search(vector, k)` keep working (RAGBOT_TASKS.md rule R2).

    Optional extras the real stores also provide: `delete_where(filters) -> int` (refuses an empty filter) and
    `all_chunks(filters=None) -> list[Chunk]`."""

    def add(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        """IN: chunks and their vectors (same length and order). Upsert by chunk.id."""
        ...

    def search(self, query_embedding: list[float], k: int, filters: Filters | None = None) -> list[RetrievedChunk]:
        """IN: a query vector, k and optional filters.  OUT: up to k RetrievedChunk, highest score first."""
        ...

    def delete_document(self, doc_id: str) -> int:
        """Remove every chunk whose doc_id matches. OUT: how many were removed."""
        ...

    def count(self, filters: Filters | None = None) -> int:
        """How many chunks are stored (matching `filters`, if given)."""
        ...


class JsonVectorStore:
    """Chunks and vectors in one JSON file, ranked by cosine similarity with NumPy."""

    def __init__(self, persist_dir: Path) -> None:
        self._path = persist_dir / STORE_FILE
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._chunks: dict[str, Chunk] = {}
        self._vectors: dict[str, list[float]] = {}
        self.revision = 0
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        data = json.loads(self._path.read_text(encoding="utf-8"))
        for item in data:
            chunk = Chunk.model_validate(item["chunk"])
            self._chunks[chunk.id] = chunk
            self._vectors[chunk.id] = item["embedding"]

    def _save(self) -> None:
        data = [{"chunk": c.model_dump(), "embedding": self._vectors[cid]} for cid, c in self._chunks.items()]
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(self._path)

    def add(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        for chunk, vector in zip(chunks, embeddings, strict=True):
            self._chunks[chunk.id] = chunk
            self._vectors[chunk.id] = list(vector)
        self.revision += 1
        self._save()

    def search(self, query_embedding: list[float], k: int, filters: Filters | None = None) -> list[RetrievedChunk]:
        filters = check_filters(filters)
        if not self._chunks or k <= 0:
            return []
        ids = [cid for cid, chunk in self._chunks.items() if filters is None or chunk_matches(chunk, filters)]
        if not ids:
            return []
        matrix = np.array([self._vectors[cid] for cid in ids], dtype=float)
        query = np.array(query_embedding, dtype=float)
        norms = np.linalg.norm(matrix, axis=1) * np.linalg.norm(query)
        dots = matrix @ query
        scores = np.divide(dots, norms, out=np.zeros_like(dots), where=norms > 0)
        best_first = np.argsort(-scores, kind="stable")[:k]
        return [RetrievedChunk(chunk=self._chunks[ids[i]], score=float(scores[i])) for i in best_first]

    def delete_document(self, doc_id: str) -> int:
        doomed = [cid for cid, chunk in self._chunks.items() if chunk.doc_id == doc_id]
        for cid in doomed:
            del self._chunks[cid]
            del self._vectors[cid]
        if doomed:
            self.revision += 1
            self._save()
        return len(doomed)

    def delete_where(self, filters: Filters) -> int:
        """Remove every chunk matching `filters`. An empty filter is refused (it would delete everything)."""
        checked = check_filters(filters)
        if checked is None:
            raise ValueError("delete_where needs at least one filter")
        doomed = [cid for cid, chunk in self._chunks.items() if chunk_matches(chunk, checked)]
        for cid in doomed:
            del self._chunks[cid]
            del self._vectors[cid]
        if doomed:
            self.revision += 1
            self._save()
        return len(doomed)

    def count(self, filters: Filters | None = None) -> int:
        checked = check_filters(filters)
        if checked is None:
            return len(self._chunks)
        return sum(1 for chunk in self._chunks.values() if chunk_matches(chunk, checked))

    def all_chunks(self, filters: Filters | None = None) -> list[Chunk]:
        checked = check_filters(filters)
        return [c for c in self._chunks.values() if checked is None or chunk_matches(c, checked)]


def _chunk_from_chroma(chunk_id: str, text: str, metadata: dict[str, Any]) -> Chunk:
    return Chunk(
        id=str(chunk_id),
        doc_id=metadata["doc_id"],
        text=text,
        source=metadata["source"],
        position=metadata["position"],
        metadata=json.loads(metadata.get("extra", "{}")),
    )


class ChromaVectorStore:
    """Chunks and vectors saved by Chroma (through LangChain) under `persist_dir`, ranked by cosine similarity."""

    def __init__(self, persist_dir: Path) -> None:
        persist_dir.mkdir(parents=True, exist_ok=True)
        self._dir = persist_dir
        self.revision = 0
        with _CLIENT_LOCK:
            first_use = not (persist_dir / CHROMA_DB_FILE).exists()
            self._db = self._open_chroma(persist_dir)
        if first_use:
            self._import_old_json_file()

    @staticmethod
    def _open_chroma(persist_dir: Path) -> Chroma:
        return Chroma(
            collection_name=COLLECTION,
            persist_directory=str(persist_dir),
            embedding_function=None,
            collection_metadata={"hnsw:space": "cosine"},
            client_settings=ChromaSettings(
                anonymized_telemetry=False, is_persistent=True, persist_directory=str(persist_dir)
            ),
        )

    @property
    def _collection(self) -> Any:
        return self._db._collection

    def _import_old_json_file(self) -> None:
        if not (self._dir / STORE_FILE).exists():
            return
        old = JsonVectorStore(self._dir)
        chunks = list(old._chunks.values())
        if chunks:
            self.add(chunks, [old._vectors[chunk.id] for chunk in chunks])
            logger.info("Copied %d chunks from %s into Chroma", len(chunks), STORE_FILE)

    def add(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have the same length")
        latest = {chunk.id: (chunk, vector) for chunk, vector in zip(chunks, embeddings, strict=True)}
        if not latest:
            return
        self.revision += 1
        items = list(latest.values())
        for start in range(0, len(items), MAX_BATCH):
            batch = items[start : start + MAX_BATCH]
            self._collection.upsert(
                ids=[chunk.id for chunk, _ in batch],
                embeddings=[list(vector) for _, vector in batch],
                documents=[chunk.text for chunk, _ in batch],
                metadatas=[self._metadata(chunk) for chunk, _ in batch],
            )

    @staticmethod
    def _metadata(chunk: Chunk) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "doc_id": chunk.doc_id,
            "source": chunk.source,
            "position": chunk.position,
            "extra": json.dumps(chunk.metadata),
        }
        for key in PROMOTED_KEYS:  # T3: top-level so `where` can filter on them (Chroma values must be text)
            value = chunk.metadata.get(key)
            if isinstance(value, str) and value:
                metadata[key] = value
        return metadata

    def search(self, query_embedding: list[float], k: int, filters: Filters | None = None) -> list[RetrievedChunk]:
        checked = check_filters(filters)
        if k <= 0 or self.count(checked) == 0:
            return []
        if checked is None:
            pairs = self._db.similarity_search_by_vector_with_relevance_scores(query_embedding, k=k)
        else:
            pairs = self._db.similarity_search_by_vector_with_relevance_scores(
                query_embedding, k=k, filter=_where(checked)
            )
        hits = [
            RetrievedChunk(
                chunk=_chunk_from_chroma(str(doc.id), doc.page_content, doc.metadata),
                score=1.0 - float(distance),
            )
            for doc, distance in pairs
        ]
        return sorted(hits, key=lambda hit: hit.score, reverse=True)[:k]

    def delete_document(self, doc_id: str) -> int:
        ids = self._db.get(where={"doc_id": doc_id}, include=[])["ids"]
        if ids:
            self.revision += 1
            self._db.delete(ids=ids)
        return len(ids)

    def delete_where(self, filters: Filters) -> int:
        """Remove every chunk matching `filters`. An empty filter is refused (it would delete everything)."""
        checked = check_filters(filters)
        if checked is None:
            raise ValueError("delete_where needs at least one filter")
        ids = self._db.get(where=_where(checked), include=[])["ids"]
        if ids:
            self.revision += 1
            self._db.delete(ids=ids)
        return len(ids)

    def count(self, filters: Filters | None = None) -> int:
        checked = check_filters(filters)
        if checked is None:
            return int(self._collection.count())
        return len(self._db.get(where=_where(checked), include=[])["ids"])

    def all_chunks(self, filters: Filters | None = None) -> list[Chunk]:
        checked = check_filters(filters)
        if checked is None:
            data = self._db.get(include=["documents", "metadatas"])
        else:
            data = self._db.get(where=_where(checked), include=["documents", "metadatas"])
        return [
            _chunk_from_chroma(chunk_id, text, metadata)
            for chunk_id, text, metadata in zip(data["ids"], data["documents"], data["metadatas"], strict=True)
        ]


class TracedVectorStore:
    """Wraps a store and traces `add`, `search` and `delete_document` in LangSmith (ids, counts and scores only)."""

    def __init__(self, inner: VectorStore) -> None:
        self.inner = inner

    def _note_backend(self) -> None:
        run = get_current_run_tree()
        if run is not None:
            run.add_metadata({"store": type(self.inner).__name__})

    @traceable(run_type="chain", name="vector_add", process_inputs=lambda i: {"chunks": len(i["chunks"])})
    def add(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        self._note_backend()
        self.inner.add(chunks, embeddings)

    @traceable(
        run_type="chain",
        name="vector_search",
        # The filters appear in the trace only when there are some, so unfiltered traces look exactly as before T3.
        process_inputs=lambda i: {"k": i["k"], "dimension": len(i["query_embedding"])}
        | ({"filters": i["filters"]} if i.get("filters") else {}),
        process_outputs=lambda hits: {
            "results": len(hits),
            "hits": [{"id": h.chunk.id, "score": round(h.score, 4)} for h in hits],
        },
    )
    def search(self, query_embedding: list[float], k: int, filters: Filters | None = None) -> list[RetrievedChunk]:
        self._note_backend()
        if filters:
            return self.inner.search(query_embedding, k, filters=filters)
        return self.inner.search(query_embedding, k)

    @traceable(
        run_type="chain",
        name="vector_delete",
        process_inputs=lambda i: {"doc_id": i["doc_id"]},
        process_outputs=lambda removed: {"removed": removed},
    )
    def delete_document(self, doc_id: str) -> int:
        self._note_backend()
        return self.inner.delete_document(doc_id)

    @traceable(
        run_type="chain",
        name="vector_delete_where",
        process_inputs=lambda i: {"filters": i["filters"]},
        process_outputs=lambda removed: {"removed": removed},
    )
    def delete_where(self, filters: Filters) -> int:
        self._note_backend()
        removed: int = getattr(self.inner, "delete_where")(filters)  # noqa: B009
        return removed

    def count(self, filters: Filters | None = None) -> int:
        return self.inner.count(filters) if filters else self.inner.count()

    @property
    def revision(self) -> int:
        return int(getattr(self.inner, "revision", 0))

    def all_chunks(self, filters: Filters | None = None) -> list[Chunk]:
        reader = getattr(self.inner, "all_chunks")  # noqa: B009
        chunks: list[Chunk] = reader(filters) if filters else reader()
        return chunks


STORES: dict[str, Callable[[Path], VectorStore]] = {
    "chroma": ChromaVectorStore,
    "json": JsonVectorStore,
}


def get_vector_store(persist_dir: str | Path | None = None) -> VectorStore:
    """Open (or create) the vector store saved in `persist_dir` (default: settings.vector_dir).

    The backend comes from VECTOR_STORE in `.env` ("chroma" or "json").
    """
    settings = get_settings()
    name = settings.vector_store.strip().lower()
    if name not in STORES:
        raise ValueError(f"Unknown vector store {name!r}. Available: {', '.join(sorted(STORES))}")
    directory = Path(persist_dir) if persist_dir is not None else settings.vector_dir
    return TracedVectorStore(STORES[name](directory))
