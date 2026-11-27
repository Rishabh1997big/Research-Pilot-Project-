"""Fixtures for the research agent -> chatbot integration tests: a stand-in knowledge base for the whole process."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.chatbot import bridge, deps
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.retriever import get_retriever
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder
from tests.research.conftest import config  # noqa: F401  (the research agent's isolated config fixture)


@pytest.fixture()
def chatbot_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The chatbot's process-wide components and report registry, replaced by stand-ins in a temp folder:
    a JSON vector store, a hash embedder and a scripted AI model (no network, no API keys)."""
    store = JsonVectorStore(tmp_path / "vectors")
    embedder = HashEmbedder()
    retriever = get_retriever(store=store, embedder=embedder, k=4)
    llm = FakeChatModel(reply="From the report [E1].")
    components = deps.Components(
        engine=LangGraphEngine(llm, retriever, [], router=True),
        chunker=get_chunker("recursive", 800, 0),
        embedder=embedder,
        store=store,
        retriever=retriever,
    )
    registry = ReportRegistry(tmp_path / "reports")
    monkeypatch.setattr(deps, "_SHARED", components)
    monkeypatch.setattr(bridge, "_registry", registry)
    return {"components": components, "registry": registry, "store": store, "llm": llm}


@pytest.fixture()
def research_kwargs() -> Callable[[Any], dict]:
    """Fakes for a whole research run (see tests/research/world.py)."""

    def kwargs(world: Any) -> dict:
        return {"llm_factory": lambda role: world.llm, "search": world.search, "fetcher": world.fetcher}

    return kwargs
