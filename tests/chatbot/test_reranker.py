"""Phase 3: reranking. Most tests use a fake reranker (instant); one uses the real model."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from langsmith import tracing_context

from app.chatbot.chat.engine import get_engine
from app.chatbot.config import get_settings
from app.chatbot.models import RetrievedChunk
from app.chatbot.vectordb.reranker import CrossEncoderReranker, RerankingRetriever, with_reranking
from app.chatbot.vectordb.retriever import VectorRetriever
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, ListStore, StaticRetriever, make_chunk


class WordReranker:
    """Fake reranker: a chunk scores 0.9 if it contains the word 'answer', otherwise 0.1."""

    model_name = "fake-reranker"

    def score(self, question: str, texts: list[str]) -> list[float]:
        return [0.9 if "answer" in t else 0.1 for t in texts]


class BrokenReranker:
    def score(self, question: str, texts: list[str]) -> list[float]:
        raise RuntimeError("model could not be loaded")


class RecordingRetriever:
    """Returns n chunks (best vector score first) and remembers the k it was asked for."""

    def __init__(self, texts: list[str]) -> None:
        self.chunks = [make_chunk(t, position=i) for i, t in enumerate(texts)]
        self.asked: list[int | None] = []

    def retrieve(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        self.asked.append(k)
        hits = [RetrievedChunk(chunk=c, score=1.0 - i * 0.1) for i, c in enumerate(self.chunks)]
        return hits[: k or len(hits)]


TEXTS = ["unrelated one", "unrelated two", "this is the answer", "unrelated three", "another answer here"]


def test_best_chunks_come_first_and_only_keep_are_returned() -> None:
    inner = RecordingRetriever(TEXTS)
    hits = RerankingRetriever(inner, WordReranker(), candidates=5, keep=2).retrieve("q")
    assert [h.chunk.text for h in hits] == [
        "this is the answer",
        "another answer here",
    ]  # the vector order is overruled
    assert [h.score for h in hits] == [0.9, 0.9]  # the reranker's score replaces the vector score


def test_asks_for_candidates_but_a_caller_can_ask_for_fewer() -> None:
    inner = RecordingRetriever(TEXTS)
    retriever = RerankingRetriever(inner, WordReranker(), candidates=5, keep=2)
    assert len(retriever.retrieve("q", k=1)) == 1
    assert inner.asked == [5]  # always fetches the candidates, whatever k is
    assert retriever.retrieve("q", k=0) == []


def test_floor_sends_nothing_when_even_the_best_chunk_is_weak() -> None:
    inner = RecordingRetriever(["nothing relevant", "still nothing"])
    assert RerankingRetriever(inner, WordReranker(), min_score=0.5).retrieve("hello") == []  # best is 0.1
    assert len(RerankingRetriever(inner, WordReranker(), keep=2, min_score=0.05).retrieve("hello")) == 2


def test_empty_results_and_a_broken_reranker_do_not_crash() -> None:
    assert RerankingRetriever(RecordingRetriever([]), WordReranker()).retrieve("q") == []
    inner = RecordingRetriever(TEXTS)
    hits = RerankingRetriever(inner, BrokenReranker(), keep=2).retrieve("q")
    assert [h.chunk.text for h in hits] == TEXTS[:2]  # falls back to the vector order, chat keeps working


def test_a_rerank_step_is_traced_with_ids_and_scores_only() -> None:
    client = MagicMock()
    with tracing_context(enabled=True, client=client):
        RerankingRetriever(RecordingRetriever(TEXTS), WordReranker(), keep=2).retrieve("q")
    run = next(c.kwargs for c in client.create_run.call_args_list if c.kwargs["name"] == "rerank")
    assert run["inputs"] == {"candidates": 5, "keep": 2}
    outputs = [c.kwargs.get("outputs") for c in client.update_run.call_args_list]
    done = next(o for o in outputs if o and "hits" in o)
    assert done["kept"] == 2 and "answer" not in str(done)  # no chunk text in the trace
    metadata: dict[str, Any] = {}
    for call in client.update_run.call_args_list:
        metadata.update(call.kwargs["extra"]["metadata"])
    assert metadata["ls_model_name"] == "fake-reranker"


def test_the_engine_skips_its_own_score_filters_for_a_reranking_retriever() -> None:
    reranking = RerankingRetriever(RecordingRetriever(TEXTS), WordReranker())
    engine = get_engine(llm=FakeChatModel(), retriever=reranking, tools=[])
    assert (engine.min_score, engine.score_margin) == (0.0, 0.0)  # type: ignore[attr-defined]
    plain = get_engine(llm=FakeChatModel(), retriever=StaticRetriever([]), tools=[])
    assert plain.score_margin == get_settings().score_margin  # type: ignore[attr-defined]  # a plain retriever keeps them


@pytest.fixture
def rerank_setting(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def use(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("RERANK_MODEL", raising=False)
        else:
            monkeypatch.setenv("RERANK_MODEL", value)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def test_with_reranking_follows_the_setting(rerank_setting: Any) -> None:
    inner = RecordingRetriever(TEXTS)
    rerank_setting("")
    assert with_reranking(inner) is inner  # an empty RERANK_MODEL switches it off
    assert with_reranking(None) is None
    rerank_setting(None)
    wrapped = with_reranking(inner)
    assert isinstance(wrapped, RerankingRetriever) and wrapped.inner is inner
    assert (wrapped.candidates, wrapped.keep, wrapped.min_score) == (10, 3, 0.0005)
    assert isinstance(wrapped.reranker, CrossEncoderReranker)


def test_the_real_model_puts_the_right_chunk_first() -> None:
    texts = [
        "The office kitchen is cleaned every Friday evening by the facilities team.",
        "Full-time employees receive 24 days of paid annual leave each year.",
        "Hotel rates are capped at 180 USD per night in standard cities.",
    ]
    store, embedder = ListStore(), HashEmbedder()
    store.add([make_chunk(t, position=i) for i, t in enumerate(texts)], embedder.embed_documents(texts))
    inner = VectorRetriever(store, embedder, k=3)
    reranker = CrossEncoderReranker("cross-encoder/ms-marco-MiniLM-L-6-v2")
    hits = RerankingRetriever(inner, reranker, candidates=3, keep=2).retrieve("How many days of annual leave do I get?")
    assert hits[0].chunk.text == texts[1] and all(0.0 <= h.score <= 1.0 for h in hits)
    assert reranker.score("anything", []) == []
