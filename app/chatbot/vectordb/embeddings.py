"""MILESTONE 4 — Embeddings.

Turn text into vectors so similar meaning -> nearby vectors.

Pick any embedding model: a hosted API (OpenAI, Voyage, Cohere ...) or a local
one (sentence-transformers, fastembed ...). Add its package with `uv add <pkg>`
and read the model name from `EMBEDDING_MODEL` in `.env`.

Rules the evaluator checks:
  - `embed_documents(texts)` returns one vector per text, in the same order.
  - Every vector has length `dimension`.
  - `embed_documents([])` returns `[]`.
  - The same text always gives (almost) the same vector.
  - `embed_query(t)` is close to `embed_documents([t])[0]`.
  - Related sentences are closer (cosine) than unrelated ones.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Protocol

from langchain_huggingface import HuggingFaceEmbeddings
from langsmith import traceable
from langsmith.run_helpers import get_current_run_tree

from app.chatbot.config import get_settings

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
BATCH_SIZE = 32


class Embedder(Protocol):
    @property
    def dimension(self) -> int:
        """Length of every vector this embedder returns."""
        ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """IN: list of texts.  OUT: list of vectors (same length and order)."""
        ...

    def embed_query(self, text: str) -> list[float]:
        """IN: one search query.  OUT: one vector."""
        ...


class LocalEmbedder(HuggingFaceEmbeddings):
    """LangChain's local embedder plus `dimension`, with both embedding calls traced in LangSmith."""

    @property
    def dimension(self) -> int:
        size = self._client.get_embedding_dimension()
        return size if size is not None else len(self.embed_query("dimension probe"))

    def _note_model(self) -> None:
        run = get_current_run_tree()
        if run is not None:
            run.add_metadata({"ls_model_name": self.model_name, "ls_provider": "huggingface"})

    @traceable(
        run_type="embedding",
        name="embed_documents",
        process_inputs=lambda i: {"texts": len(i["texts"])},
        process_outputs=lambda vectors: {"vectors": len(vectors), "dimension": len(vectors[0]) if vectors else 0},
    )
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._note_model()
        return super().embed_documents(texts)

    @traceable(
        run_type="embedding",
        name="embed_query",
        process_inputs=lambda i: {"chars": len(i["text"])},
        process_outputs=lambda vector: {"dimension": len(vector)},
    )
    def embed_query(self, text: str) -> list[float]:
        self._note_model()
        return super().embed_query(text)


@lru_cache(maxsize=4)
def _load_embedder(model_name: str) -> Embedder:
    """Build the embedder once per model name (loading the model takes seconds)."""
    return LocalEmbedder(
        model=model_name,
        encode_kwargs={"normalize_embeddings": True, "batch_size": BATCH_SIZE},
    )


def get_embedder() -> Embedder:
    """Return the configured embedder (model from EMBEDDING_MODEL in `.env`, default DEFAULT_MODEL)."""
    return _load_embedder(get_settings().embedding_model.strip() or DEFAULT_MODEL)
