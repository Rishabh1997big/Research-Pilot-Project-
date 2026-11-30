"""Task T13: the chatbot warms its models up in the background at start-up and logs how long steps take."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.chatbot import warmup as warmup_module
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.config import get_settings
from app.chatbot.deps import Components
from app.chatbot.vectordb.hybrid import HybridRetriever
from app.chatbot.vectordb.reranker import RerankingRetriever
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import JsonVectorStore
from app.chatbot.warmup import WARMUP_QUERY, chatbot_lifespan, start_warmup, warm_up
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever, make_chunk


class CountingEmbedder(HashEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.queries: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return super().embed_query(text)


class CountingReranker:
    model_name = "fake"

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, question: str, texts: list[str]) -> list[float]:
        self.calls.append((question, texts))
        return [0.5 for _ in texts]


def _components(tmp_path: Any, embedder: Any = None, reranker: Any = None) -> Components:
    embedder = embedder or CountingEmbedder()
    store = JsonVectorStore(tmp_path / "store")
    retriever: Any = VectorRetriever(store, embedder, k=3)
    retriever = HybridRetriever(retriever, candidates=4)
    if reranker is not None:
        retriever = RerankingRetriever(retriever, reranker, candidates=4, keep=2)
    engine = LangGraphEngine(FakeChatModel(), retriever, [])
    return Components(engine=engine, embedder=embedder, store=store, retriever=retriever)


def test_warm_up_loads_the_embedder_the_search_and_the_reranker(tmp_path: Any) -> None:
    embedder, reranker = CountingEmbedder(), CountingReranker()
    timings = warm_up(_components(tmp_path, embedder, reranker))
    assert set(timings) == {"embedder", "search", "reranker"} and all(t >= 0 for t in timings.values())
    assert embedder.queries.count(WARMUP_QUERY) >= 2  # directly, and through the search
    assert reranker.calls == [(WARMUP_QUERY, [WARMUP_QUERY])]


def test_warm_up_without_a_reranker_or_search(tmp_path: Any) -> None:
    assert set(warm_up(_components(tmp_path))) == {"embedder", "search"}
    assert warm_up(Components(engine=LangGraphEngine(FakeChatModel(), None, []))) == {}


def test_a_failing_step_is_skipped_and_never_raises(tmp_path: Any, caplog: pytest.LogCaptureFixture) -> None:
    class Broken(CountingEmbedder):
        def embed_query(self, text: str) -> list[float]:
            raise RuntimeError("model file missing")

    reranker = CountingReranker()
    with caplog.at_level(logging.ERROR):
        timings = warm_up(_components(tmp_path, Broken(), reranker))
    assert "embedder" not in timings and "search" not in timings
    assert "model file missing" in caplog.text  # the details are in the log, not lost
    assert "reranker" in timings, "one failing step does not stop the others"


def _app() -> FastAPI:
    return FastAPI(lifespan=chatbot_lifespan)


def test_start_up_warms_in_the_background_when_enabled(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    embedder = CountingEmbedder()
    comps = _components(tmp_path, embedder)
    monkeypatch.setattr(warmup_module, "get_settings", lambda: replace(get_settings(), warmup=True))
    monkeypatch.setattr(warmup_module, "shared_components", lambda: comps)
    monkeypatch.setattr(warmup_module, "start_warmup", lambda app: start_warmup(app, lambda: comps))
    app = _app()
    with TestClient(app):
        app.state.warmup_thread.join(timeout=10)
    assert embedder.queries, "the embedder was warmed during start-up"


def test_nothing_starts_when_warm_up_is_off() -> None:
    assert get_settings().warmup is False  # tests switch it off (tests/conftest.py)
    app = _app()
    with TestClient(app):
        assert not hasattr(app.state, "warmup_thread")


def test_a_failing_build_does_not_stop_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> Components:
        raise RuntimeError("cannot build")

    monkeypatch.setattr(warmup_module, "get_settings", lambda: replace(get_settings(), warmup=True))
    app = _app()
    thread = start_warmup(app, boom)
    assert thread is not None
    thread.join(timeout=10)
    assert not thread.is_alive()


def test_search_and_answer_times_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    engine = LangGraphEngine(FakeChatModel(reply="ok"), StaticRetriever([make_chunk("Leave is 24 days.")]), [])
    with caplog.at_level(logging.INFO, logger="app.chatbot.chat.engine"):
        engine.invoke("How much leave?", [], "s1")
    assert any(r.getMessage().startswith("search: ") and "1 chunks" in r.getMessage() for r in caplog.records)
    assert any(r.getMessage().startswith("answer: ") and r.getMessage().endswith(" ms") for r in caplog.records)
