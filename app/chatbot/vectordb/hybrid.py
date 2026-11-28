"""Hybrid search: meaning (vectors) plus exact words (keywords).

    question -> vector search ─┐
                               ├─ merge the two lists (Reciprocal Rank Fusion) -> the candidates
    question -> keyword search ┘

Components: KeywordIndex (BM25 over chunk texts), fuse (Reciprocal Rank Fusion), HybridRetriever (runs both searches
and fuses them), with_hybrid (factory used by app/deps.py; honours HYBRID_SEARCH).

RRF uses only each chunk's position in each list, so the vector scores (about 0..1) and BM25 scores (unbounded)
never need to be put on one scale. See docs/DOCS_RERANKER_FINAL.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from langsmith import traceable
from rank_bm25 import BM25Okapi

from app.chatbot.config import get_settings
from app.chatbot.models import Chunk, RetrievedChunk
from app.chatbot.vectordb.retriever import Retriever, VectorRetriever
from app.chatbot.vectordb.store import Filters

logger = logging.getLogger(__name__)

RRF_K = 60


def _words(text: str) -> list[str]:
    """Lowercase words and numbers: 'Extension 4410!' -> ['extension', '4410'] (no stemming, no stop words)."""
    return re.findall(r"[a-z0-9]+", text.lower())


def _index_text(chunk: Chunk) -> str:
    """The words a chunk is found by. A report chunk also carries its section title, as the embedder and the reranker
    already read it: a short section ("Energy expenses are 25% to 35% ...") is then also found by its heading
    ("Operational Cost Factors"). Other chunks: just the text, as before."""
    metadata = getattr(chunk, "metadata", None) or {}
    title = metadata.get("section_title")
    if metadata.get("kind") == "report" and isinstance(title, str) and title.strip():
        return f"{title}: {chunk.text}"
    return chunk.text


class KeywordIndex:
    """An in-memory BM25 index over a list of chunks."""

    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self._bm25 = BM25Okapi([_words(_index_text(chunk)) for chunk in chunks]) if chunks else None

    def search(self, query: str, k: int) -> list[RetrievedChunk]:
        """The `k` chunks that best match the query words, best first. Chunks sharing no word are never returned."""
        words = _words(query)
        if self._bm25 is None or not words or k <= 0:
            return []
        scores = self._bm25.get_scores(words)
        best = sorted(range(len(self.chunks)), key=lambda i: scores[i], reverse=True)[:k]
        return [RetrievedChunk(chunk=self.chunks[i], score=float(scores[i])) for i in best if scores[i] > 0]


def fuse(lists: list[list[RetrievedChunk]], k: int) -> list[RetrievedChunk]:
    """Merge ranked lists: add 1 / (RRF_K + rank) for every list a chunk appears in (matched by `chunk.id`).

    The returned score is this fusion total (about 0.03), not a similarity.
    """
    fused: dict[str, tuple[Chunk, float]] = {}
    for hits in lists:
        for rank, hit in enumerate(hits, 1):
            chunk, total = fused.get(hit.chunk.id, (hit.chunk, 0.0))
            fused[hit.chunk.id] = (chunk, total + 1.0 / (RRF_K + rank))
    best = sorted(fused.values(), key=lambda pair: pair[1], reverse=True)[:k]
    return [RetrievedChunk(chunk=chunk, score=total) for chunk, total in best]


MAX_KEYWORD_INDEXES = 32  # one per filter (= per report) in use; the oldest is dropped beyond this


class HybridRetriever:
    """Wraps a vector retriever: also searches the chunks by keyword and merges the two result lists.

    There is one keyword index per filter (T4): the whole store when unfiltered, otherwise only the chunks that match,
    e.g. one report. So BM25 word statistics come from the report being asked about, and an index covers only that
    report's chunks. An index is rebuilt, lazily on its next search, whenever the store changes. If the store cannot
    list its chunks, or keyword search fails, this behaves like the plain retriever.
    """

    filters_itself = True

    def __init__(self, inner: VectorRetriever, *, candidates: int = 10) -> None:
        self.inner = inner
        self.candidates = candidates
        self._indexes: dict[tuple[tuple[str, str], ...], tuple[tuple[int, int], KeywordIndex]] = {}
        self.index_builds = 0  # how many times an index was (re)built; handy in tests and when tuning

    def _keyword_index(self, filters: Filters | None = None) -> KeywordIndex | None:
        store: Any = self.inner.store
        if not hasattr(store, "all_chunks"):
            return None
        key = tuple(sorted((filters or {}).items()))
        version = (int(getattr(store, "revision", 0)), store.count(filters) if filters else store.count())
        cached = self._indexes.get(key)
        if cached is not None and cached[0] == version:
            return cached[1]
        index = KeywordIndex(store.all_chunks(filters) if filters else store.all_chunks())
        self.index_builds += 1
        self._indexes.pop(key, None)
        self._indexes[key] = (version, index)
        while len(self._indexes) > MAX_KEYWORD_INDEXES:
            self._indexes.pop(next(iter(self._indexes)))
        return index

    @traceable(
        run_type="chain",
        name="keyword_search",
        process_inputs=lambda i: {"k": i["k"]},
        process_outputs=lambda hits: {"results": len(hits), "ids": [h.chunk.id for h in hits]},
    )
    def _keyword_search(self, query: str, k: int, filters: Filters | None = None) -> list[RetrievedChunk]:
        try:
            index = self._keyword_index(filters)
            return index.search(query, k) if index is not None else []
        except Exception:
            logger.exception("Keyword search failed; using the meaning search only")
            return []

    def retrieve(self, query: str, k: int | None = None, filters: Filters | None = None) -> list[RetrievedChunk]:
        """Run both searches over a pool of candidates and return the best `k` of the fused ranking."""
        limit = k if k is not None else self.candidates
        if limit <= 0 or not query.strip():
            return []
        pool = max(self.candidates, limit)
        if filters:
            by_meaning = self.inner.retrieve(query, k=pool, filters=filters)
        else:
            by_meaning = self.inner.retrieve(query, k=pool)
        by_words = self._keyword_search(query, pool, filters)
        return fuse([by_meaning, by_words], limit)


def with_hybrid(retriever: Retriever | None) -> Retriever | None:
    """Wrap `retriever` for hybrid search when HYBRID_SEARCH is on (only a vector retriever qualifies)."""
    settings = get_settings()
    if not settings.hybrid_search or not isinstance(retriever, VectorRetriever):
        return retriever
    return HybridRetriever(retriever, candidates=settings.rerank_candidates)
