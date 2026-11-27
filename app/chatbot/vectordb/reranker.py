"""Reranking: fetch more chunks, let a second model pick the best few.

    question -> vector search (10 candidates) -> reranker scores each -> keep the best 3 -> the AI

A reranker (a cross-encoder) reads the question and one chunk together and scores how well the chunk answers it.
See docs/DOCS_RERANKER_FINAL.md.

Components: Reranker (interface), CrossEncoderReranker (local sentence-transformers model, no API key),
RerankingRetriever (fetch candidates, rerank, apply a relevance floor, keep the best few),
with_reranking (factory used by app/deps.py; RERANK_MODEL empty = disabled).

Two jobs, one model: ORDER the chunks, and GATE them (if even the best chunk scores below RERANK_MIN_SCORE the
message is not about the documents, so return nothing). If the model cannot load or run, the candidates are returned
in their original order instead of failing.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any, Protocol

from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree

from app.chatbot.config import get_settings
from app.chatbot.models import RetrievedChunk
from app.chatbot.vectordb.retriever import Retriever
from app.chatbot.vectordb.store import Filters

logger = logging.getLogger(__name__)


class Reranker(Protocol):
    def score(self, question: str, texts: list[str]) -> list[float]:
        """IN: a question and some texts.  OUT: one score per text, 0 to 1, higher = answers the question better."""
        ...


@lru_cache(maxsize=2)
def _load_model(model_name: str) -> Any:
    from sentence_transformers import CrossEncoder

    return CrossEncoder(model_name)


class CrossEncoderReranker:
    """A local cross-encoder model. Scores are forced to 0..1 with a sigmoid."""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name

    def score(self, question: str, texts: list[str]) -> list[float]:
        if not texts:
            return []
        import torch

        scores = _load_model(self.model_name).predict(
            [(question, text) for text in texts], activation_fn=torch.nn.Sigmoid(), show_progress_bar=False
        )
        return [float(s) for s in scores]


def rerank_text(chunk: Any) -> str:
    """What the reranker reads for a chunk. A report chunk is read with its section title in front, exactly as the
    embedder saw it ("Market size: ..."): the title often carries the topic the body only implies, and without it
    a question about that topic can score below the relevance floor and be refused wrongly.
    Other chunks: just the text."""
    title = (getattr(chunk, "metadata", None) or {}).get("section_title")
    return f"{title}: {chunk.text}" if isinstance(title, str) and title.strip() else str(chunk.text)


class RerankingRetriever:
    """Wraps a retriever: asks it for `candidates` chunks, reranks them and returns the best `keep`.

    If the best chunk scores below `min_score`, NO chunks are returned (0 disables this gate). If the reranker
    cannot run, the inner retriever's order is used.
    """

    filters_itself = True

    def __init__(
        self, inner: Retriever, reranker: Reranker, *, candidates: int = 10, keep: int = 3, min_score: float = 0.0
    ) -> None:
        self.inner = inner
        self.reranker = reranker
        self.candidates = candidates
        self.keep = keep
        self.min_score = min_score

    @traceable(
        run_type="chain",
        name="rerank",
        process_inputs=lambda i: {"candidates": len(i["hits"]), "keep": i["keep"]},
        process_outputs=lambda chosen: {
            "kept": len(chosen),
            "hits": [{"id": h.chunk.id, "score": round(h.score, 4)} for h in chosen],
        },
    )
    def _rerank(self, question: str, hits: list[RetrievedChunk], keep: int) -> list[RetrievedChunk]:
        run = get_current_run_tree()
        if run is not None:
            run.add_metadata({"ls_model_name": getattr(self.reranker, "model_name", type(self.reranker).__name__)})
        scores = self.reranker.score(question, [rerank_text(hit.chunk) for hit in hits])
        ranked = sorted(zip(scores, hits, strict=True), key=lambda pair: pair[0], reverse=True)
        chosen = [RetrievedChunk(chunk=hit.chunk, score=score) for score, hit in ranked]
        if chosen[0].score < self.min_score:
            return []
        return chosen[:keep]

    def retrieve(self, query: str, k: int | None = None, filters: Filters | None = None) -> list[RetrievedChunk]:
        """Fetch candidates (only from what `filters` allows), rerank them and return the best `k` (default `keep`)."""
        keep = k if k is not None else self.keep
        if keep <= 0:
            return []
        pool = max(self.candidates, keep)
        hits = self.inner.retrieve(query, k=pool, filters=filters) if filters else self.inner.retrieve(query, k=pool)
        if not hits:
            return []
        try:
            return self._rerank(query, hits, keep)
        except Exception:
            logger.exception("Reranking failed; using the vector-search order")
            return hits[:keep]


def with_reranking(retriever: Retriever | None) -> Retriever | None:
    """Wrap `retriever` with the reranker named by RERANK_MODEL (empty = leave it as it is)."""
    settings = get_settings()
    if retriever is None or not settings.rerank_model.strip():
        return retriever
    return RerankingRetriever(
        retriever,
        CrossEncoderReranker(settings.rerank_model.strip()),
        candidates=settings.rerank_candidates,
        keep=settings.rerank_keep,
        min_score=settings.rerank_min_score,
    )
