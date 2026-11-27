"""MILESTONE 7 — Retriever.

Glue between a question and the vector store: embed the query, search, and
(optionally) post-process — score threshold, de-duplication, MMR, re-ranking.

`VectorRetriever` is deliberately minimal. Quality improvements are composed around it as wrappers that expose the
same `Retriever` interface (assembled in `build_components` in app/deps.py):

    VectorRetriever            this file          meaning-based search (the baseline)
      └─ HybridRetriever       hybrid.py          + exact-word (BM25) search, merged with Reciprocal Rank Fusion
           └─ RerankingRetriever  reranker.py     + cross-encoder re-scoring, keeps only the best few

Rules the evaluator checks:
  - `retrieve(query)` returns at most `k` RetrievedChunk, best first.
  - `retrieve(query, k=2)` overrides the default k.
  - It uses the embedder and store it was GIVEN (the evaluator passes its own).
  - It shows up in LangSmith as a run with run_type="retriever"
    (hint: `from langsmith import traceable` and `@traceable(run_type="retriever")`).
"""

from __future__ import annotations

from typing import Protocol

from langsmith import traceable

from app.chatbot.config import get_settings
from app.chatbot.models import RetrievedChunk
from app.chatbot.vectordb.embeddings import Embedder, get_embedder
from app.chatbot.vectordb.store import Filters, VectorStore, get_vector_store


class Retriever(Protocol):
    def retrieve(self, query: str, k: int | None = None, filters: Filters | None = None) -> list[RetrievedChunk]:
        """IN: a user question, optional k, optional store filters (T4, e.g. {"report_id": ...}).
        OUT: the most relevant chunks. Callers pass `filters` ONLY when they have one (RAGBOT_TASKS.md rule R2)."""
        ...


class VectorRetriever:
    """Embeds the question, asks the store for the nearest chunks, returns them best first."""

    def __init__(self, store: VectorStore, embedder: Embedder, k: int) -> None:
        self.store = store
        self.embedder = embedder
        self.k = k

    @traceable(run_type="retriever", name="retrieve")
    def retrieve(self, query: str, k: int | None = None, filters: Filters | None = None) -> list[RetrievedChunk]:
        limit = k if k is not None else self.k
        if limit <= 0 or not query.strip():
            return []
        vector = self.embedder.embed_query(query)
        hits = self.store.search(vector, limit, filters=filters) if filters else self.store.search(vector, limit)
        return sorted(hits, key=lambda hit: hit.score, reverse=True)[:limit]


def get_retriever(
    store: VectorStore | None = None,
    embedder: Embedder | None = None,
    k: int | None = None,
) -> Retriever:
    """Build a baseline retriever; anything not given comes from `.env` (k = TOP_K)."""
    return VectorRetriever(
        store=store if store is not None else get_vector_store(),
        embedder=embedder if embedder is not None else get_embedder(),
        k=k if k is not None else get_settings().top_k,
    )
