"""Checkpoints inside the chat engine: off means unchanged, on means no double counting and tidy clean-up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import BaseMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from app.chatbot import deps
from app.chatbot.chat.checkpoints import build_checkpointer
from app.chatbot.chat.engine import LangGraphEngine, get_engine
from app.chatbot.config import Settings, get_settings
from app.chatbot.deps import Components
from app.chatbot.models import Message
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever, make_chunk


def _settings(tmp_path: Path, mode: str = "memory") -> Settings:
    return Settings(
        data_dir=tmp_path,
        sessions_dir=tmp_path / "s",
        documents_dir=tmp_path / "d",
        vector_dir=tmp_path / "v",
        checkpointing=mode,
        checkpoint_db=tmp_path / "cp.sqlite",
    )


def _saver(tmp_path: Path, mode: str = "memory") -> BaseCheckpointSaver[Any]:
    saver = build_checkpointer(_settings(tmp_path, mode))
    assert saver is not None
    return saver


def _threads(saver: BaseCheckpointSaver[Any]) -> set[str]:
    return {str(c.config["configurable"]["thread_id"]) for c in saver.list(None)}


def _engine(saver: BaseCheckpointSaver[Any] | None, llm: FakeChatModel | None = None) -> LangGraphEngine:
    chunk = make_chunk("Annual leave is 24 days.", source="leave.md")
    return LangGraphEngine(llm or FakeChatModel(reply="24 days"), StaticRetriever([chunk]), [], checkpointer=saver)


class _Spy:
    """Wraps the compiled graph and records the `config` it is run with."""

    def __init__(self, graph: Any) -> None:
        self.graph, self.configs = graph, []

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        self.configs.append(kwargs["config"])
        return self.graph.invoke(*args, **kwargs)

    def stream(self, *args: Any, **kwargs: Any) -> Any:
        self.configs.append(kwargs["config"])
        return self.graph.stream(*args, **kwargs)


class _FailingModel(FakeChatModel):
    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the AI service is down")


def test_off_is_exactly_the_plain_engine() -> None:
    engine = _engine(None)
    spy = _Spy(engine.graph)
    engine.graph = spy
    engine.invoke("How many days?", [], "chat-1")
    list(engine.stream("How many days?", [], "chat-1"))
    assert engine.checkpointer is None
    assert spy.configs == [{"metadata": {"session_id": "chat-1"}}] * 2  # no thread id, nothing new


def test_get_engine_ignores_the_environment_unless_a_saver_is_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHECKPOINTING", "memory")
    get_settings.cache_clear()
    try:
        assert get_engine(llm=FakeChatModel(), retriever=None, tools=[]).checkpointer is None  # type: ignore[attr-defined]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_on_the_model_never_receives_the_chat_twice(tmp_path: Path) -> None:
    llm = FakeChatModel(reply="ok")
    engine = _engine(_saver(tmp_path), llm)
    history: list[Message] = []
    received = []
    for question in ("first", "second", "third"):
        engine.invoke(question, history, "chat-1")
        received.append(len([m for m in llm.calls[-1] if m.type in ("human", "ai")]))
        history += [Message(role="user", content=question), Message(role="assistant", content="ok")]
    assert received == [1, 3, 5]  # exactly the chat so far plus the new question, never repeated


def test_on_and_off_give_the_same_answer_and_sources(tmp_path: Path) -> None:
    plain, with_saver = _engine(None), _engine(_saver(tmp_path))
    assert with_saver.invoke("How many days?", [], "chat-1") == plain.invoke("How many days?", [], "chat-1")
    assert (
        list(with_saver.stream("How many days?", [], "chat-1"))[-1]
        == list(plain.stream("How many days?", [], "chat-1"))[-1]
    )


@pytest.mark.parametrize("mode", ["memory", "sqlite"])
def test_a_finished_answer_leaves_no_snapshots(tmp_path: Path, mode: str) -> None:
    saver = _saver(tmp_path, mode)
    engine = _engine(saver)
    engine.invoke("How many days?", [], "chat-1")
    list(engine.stream("How many days?", [], "chat-1"))
    assert _threads(saver) == set()


def test_each_answer_uses_its_own_thread(tmp_path: Path) -> None:
    engine = _engine(_saver(tmp_path))
    spy = _Spy(engine.graph)
    engine.graph = spy
    engine.invoke("one", [], "chat-1")
    engine.invoke("two", [], "chat-1")
    threads = [c["configurable"]["thread_id"] for c in spy.configs]
    assert len(set(threads)) == 2 and all(t.startswith("chat-1:") for t in threads)


def test_a_failed_answer_keeps_its_snapshots_and_still_raises(tmp_path: Path) -> None:
    saver = _saver(tmp_path)
    engine = _engine(saver, _FailingModel())
    with pytest.raises(RuntimeError, match="down"):
        engine.invoke("How many days?", [], "chat-1")
    kept = _threads(saver)
    assert len(kept) == 1 and next(iter(kept)).startswith("chat-1:")  # the retrieve step was saved before the failure


def test_a_stream_closed_early_keeps_its_snapshots(tmp_path: Path) -> None:
    saver = _saver(tmp_path)
    stream = _engine(saver).stream("How many days?", [], "chat-1")
    next(stream)  # the browser read the first piece ...
    stream.close()  # ... and then the tab was closed
    assert len(_threads(saver)) == 1


def test_deleting_a_chat_removes_its_kept_snapshots(client: TestClient, tmp_path: Path) -> None:
    saver = _saver(tmp_path)
    engine = _engine(saver, _FailingModel())
    with pytest.raises(RuntimeError):
        engine.invoke("How many days?", [], "placeholder")
    session_id = client.post("/api/sessions", json={}).json()["id"]
    with pytest.raises(RuntimeError):
        engine.invoke("How many days?", [], session_id)
    assert len(_threads(saver)) == 2
    client.app.state.components = Components(engine=engine, checkpointer=saver)  # type: ignore[attr-defined]
    assert client.delete(f"/api/sessions/{session_id}").status_code == 204
    assert {t.split(":")[0] for t in _threads(saver)} == {"placeholder"}  # only the other chat's snapshot is left


def _patch_heavy_parts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: Settings) -> None:
    monkeypatch.setattr(deps, "get_settings", lambda: settings)
    monkeypatch.setattr(deps, "get_embedder", lambda: HashEmbedder())
    monkeypatch.setattr(deps, "get_vector_store", lambda: JsonVectorStore(tmp_path / "vs"))
    monkeypatch.setattr(deps, "with_reranking", lambda retriever: retriever)  # do not load the reranker model
    monkeypatch.setattr(
        deps,
        "get_engine",
        lambda retriever, checkpointer, **_: LangGraphEngine(FakeChatModel(), retriever, [], checkpointer=checkpointer),
    )


def test_a_broken_checkpoint_setting_does_not_break_the_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_heavy_parts(monkeypatch, tmp_path, _settings(tmp_path, "banana"))
    components = deps.build_components()
    assert "checkpointer" in components.missing and components.checkpointer is None
    assert isinstance(components.engine, LangGraphEngine) and components.engine.checkpointer is None


def test_the_app_wires_the_saver_into_the_engine_when_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_heavy_parts(monkeypatch, tmp_path, _settings(tmp_path, "sqlite"))
    components = deps.build_components()
    assert components.checkpointer is not None
    assert components.engine.checkpointer is components.checkpointer  # type: ignore[attr-defined]
    assert "checkpointer" not in components.missing


def test_the_app_builds_no_saver_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_heavy_parts(monkeypatch, tmp_path, _settings(tmp_path, "off"))
    components = deps.build_components()
    assert components.checkpointer is None and not (tmp_path / "cp.sqlite").exists()
