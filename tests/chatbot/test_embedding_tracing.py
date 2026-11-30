"""Embedding calls show up in LangSmith with the model name (real local model, fake client: nothing is sent)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from langsmith import tracing_context

from app.chatbot.models import Chunk
from app.chatbot.vectordb.embeddings import get_embedder
from app.chatbot.vectordb.retriever import VectorRetriever
from tests.chatbot.fakes import ListStore


def _runs(client: MagicMock) -> dict[str, dict[str, Any]]:
    return {call.kwargs["name"]: call.kwargs for call in client.create_run.call_args_list}


def _metadata(client: MagicMock) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for call in client.update_run.call_args_list:
        merged.update(call.kwargs["extra"]["metadata"])
    return merged


def test_embed_documents_is_an_embedding_run_with_the_model() -> None:
    client = MagicMock()
    with tracing_context(enabled=True, client=client):
        vectors = get_embedder().embed_documents(["leave policy", "expense policy"])
    run = _runs(client)["embed_documents"]
    assert run["run_type"] == "embedding" and run["inputs"] == {"texts": 2}  # a count, not the texts
    assert _metadata(client)["ls_model_name"] == "BAAI/bge-small-en-v1.5"
    outputs = [call.kwargs["outputs"] for call in client.update_run.call_args_list]
    assert {"vectors": 2, "dimension": len(vectors[0])} in outputs


def test_a_question_embedding_is_its_own_step_under_retrieve() -> None:
    embedder = get_embedder()
    store = ListStore()
    chunk = Chunk(id="d:0", doc_id="d", text="Annual leave is 24 days.", source="leave.md", position=0)
    store.add([chunk], embedder.embed_documents([chunk.text]))
    client = MagicMock()
    with tracing_context(enabled=True, client=client):
        VectorRetriever(store, embedder, k=1).retrieve("How many days of leave?")
    runs = _runs(client)
    assert runs["retrieve"]["run_type"] == "retriever"
    assert runs["embed_query"]["run_type"] == "embedding"
    assert runs["embed_query"]["parent_run_id"] == runs["retrieve"]["id"]
    assert runs["embed_query"]["inputs"] == {"chars": len("How many days of leave?")}


def test_nothing_changes_when_tracing_is_off() -> None:
    embedder = get_embedder()
    assert embedder.embed_documents([]) == []
    assert len(embedder.embed_query("hello")) == embedder.dimension
