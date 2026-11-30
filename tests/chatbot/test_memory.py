"""Conversation memory: off means the classic engine; on means old messages become a summary and facts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.chatbot.chat.checkpoints import build_checkpointer
from app.chatbot.chat.engine import LangGraphEngine, _dropped_count, _trim_history, get_engine
from app.chatbot.chat.memory import (
    ChatMemory,
    _clean_facts,
    _parse,
    build_memory_store,
    forget_memory,
    in_memory_store,
    load_memory,
    render_memory,
    save_memory,
)
from app.chatbot.config import Settings, get_settings
from app.chatbot.deps import Components
from app.chatbot.models import Message
from tests.chatbot.fakes import FakeChatModel

BUDGET = 60  # tokens: small enough that a handful of messages overflows it


class MemoryModel(FakeChatModel):
    """Answers normally, except when asked to update the memory: then it returns the scripted JSON (or fails)."""

    memory_reply: str = json.dumps(
        {"summary": "The user introduced themselves and asked about leave.", "facts": ["name: Priya"]}
    )
    memory_calls: list[list[BaseMessage]] = []
    fail_memory: bool = False

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if messages and "maintain the memory" in str(messages[0].content):
            self.memory_calls.append(list(messages))
            if self.fail_memory:
                raise RuntimeError("the AI service is down")
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.memory_reply))])
        return super()._generate(messages, *args, **kwargs)


def _engine(
    llm: MemoryModel | None = None, *, summary: bool = True, facts: bool = True, store: Any = None
) -> LangGraphEngine:
    return LangGraphEngine(
        llm or MemoryModel(reply="ok"),
        None,
        [],
        history_max_tokens=BUDGET,
        store=store if store is not None else in_memory_store(),
        memory_summary=summary,
        memory_facts=facts,
    )


def _chat(engine: LangGraphEngine, turns: int, session_id: str = "chat-1", start: int = 0) -> list[Message]:
    """Run `turns` questions the way the application does: send the saved history, then save the new pair."""
    history: list[Message] = []
    for i in range(start, start + turns):
        question = f"Question number {i}: tell me something about leave"
        engine.invoke(question, history, session_id)
        history += [Message(role="user", content=question), Message(role="assistant", content="ok")]
    return history


def _system(llm: MemoryModel) -> str:
    """The system instruction of the newest ANSWER call (not a memory call)."""
    return str(llm.calls[-1][0].content)


# ---- off means the classic engine --------------------------------------------------------------------------------


def test_memory_off_has_no_memory_step_and_no_store() -> None:
    engine = LangGraphEngine(MemoryModel(reply="ok"), None, [], history_max_tokens=BUDGET)
    assert "memory" not in engine.graph.get_graph().nodes and engine.store is None and not engine.memory_enabled


def test_a_store_with_both_switches_off_still_adds_no_step() -> None:
    engine = _engine(summary=False, facts=False)
    assert "memory" not in engine.graph.get_graph().nodes


def test_get_engine_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMORY_SUMMARY", "true")
    monkeypatch.setenv("MEMORY_FACTS", "true")
    get_settings.cache_clear()
    try:
        engine = get_engine(llm=MemoryModel(), retriever=None, tools=[])
        assert not engine.memory_enabled  # type: ignore[attr-defined]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_classic_engine_never_adds_memory_text_to_the_prompt() -> None:
    llm = MemoryModel(reply="ok")
    engine = LangGraphEngine(llm, None, [], history_max_tokens=BUDGET)
    _chat(engine, 12)
    assert "Summary" not in _system(llm) and "facts" not in _system(llm) and llm.memory_calls == []


# ---- when it runs ---------------------------------------------------------------------------------------------------


def test_a_short_chat_makes_no_memory_call_and_adds_nothing() -> None:
    llm = MemoryModel(reply="ok")
    _chat(_engine(llm), 2)
    assert llm.memory_calls == [] and "Summary" not in _system(llm)


def test_a_long_chat_folds_dropped_messages_into_memory_and_shows_it_to_the_model() -> None:
    llm = MemoryModel(reply="ok")
    _chat(_engine(llm), 12)
    assert len(llm.memory_calls) >= 1
    assert "Summary of the earlier conversation" in _system(llm) and "The user introduced themselves" in _system(llm)
    assert "Known facts about the user" in _system(llm) and "- name: Priya" in _system(llm)


def test_nothing_is_summarised_twice() -> None:
    llm = MemoryModel(reply="ok")
    store = in_memory_store()
    engine = _engine(llm, store=store)
    history = _chat(engine, 12)
    calls_before = len(llm.memory_calls)
    covered = load_memory(store, "chat-1").covered
    assert covered > 0
    engine.invoke("Question number 99", history, "chat-1")  # one more turn: only the NEW overflow may be folded in
    new_calls = len(llm.memory_calls) - calls_before
    assert new_calls <= 1
    assert load_memory(store, "chat-1").covered >= covered
    asked = _dropped_count(_body(history, "Question number 99"), BUDGET)
    assert load_memory(store, "chat-1").covered == asked  # exactly the messages that left the window, no more


def _body(history: list[Message], question: str) -> list[Any]:
    from langchain_core.messages import AIMessage as AI
    from langchain_core.messages import HumanMessage as Human

    body: list[Any] = [Human(content=m.content) if m.role == "user" else AI(content=m.content) for m in history]
    return [*body, Human(content=question)]


def test_a_repeated_turn_with_the_same_history_makes_no_new_memory_call() -> None:
    llm = MemoryModel(reply="ok")
    engine = _engine(llm)
    history = _chat(engine, 12)
    engine.invoke("Question number 99", history, "chat-1")
    calls = len(llm.memory_calls)
    engine.invoke("Question number 99", history, "chat-1")  # same history again: nothing new dropped out
    assert len(llm.memory_calls) == calls


def test_dropped_count_matches_what_the_trimming_removes_and_never_shrinks() -> None:
    history = _chat(_engine(), 14)
    previous = 0
    for size in range(2, len(history) + 1):
        messages = _body(history[:size], "next question")
        dropped = _dropped_count(messages, BUDGET)
        kept_earlier = len(_trim_history(messages, BUDGET)) - 1  # minus the question itself
        assert dropped == (len(messages) - 1) - kept_earlier
        assert dropped >= previous
        previous = dropped
    assert _dropped_count(_body(history, "q"), 0) == 0  # no budget, nothing dropped


# ---- the two switches ----------------------------------------------------------------------------


def test_summary_only_shows_no_facts_and_asks_only_for_a_summary() -> None:
    llm = MemoryModel(reply="ok")
    _chat(_engine(llm, facts=False), 12)
    assert "Summary of the earlier conversation" in _system(llm) and "Known facts" not in _system(llm)
    asked = str(llm.memory_calls[0][0].content)
    assert '"summary"' in asked and '"facts"' not in asked


def test_facts_only_shows_no_summary_and_asks_only_for_facts() -> None:
    llm = MemoryModel(reply="ok")
    _chat(_engine(llm, summary=False), 12)
    assert "Known facts about the user" in _system(llm) and "Summary of the earlier conversation" not in _system(llm)
    asked = str(llm.memory_calls[0][0].content)
    assert '"facts"' in asked and '"summary"' not in asked


# ---- it never breaks the chat ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["not json at all", "{broken", "[1, 2, 3]", ""])
def test_an_unusable_memory_answer_leaves_the_chat_working_and_retries_later(bad: str) -> None:
    llm = MemoryModel(reply="ok", memory_reply=bad)
    store = in_memory_store()
    engine = _engine(llm, store=store)
    history = _chat(engine, 12)
    assert load_memory(store, "chat-1").is_empty() and load_memory(store, "chat-1").covered == 0
    assert "Summary" not in _system(llm)
    n = len(llm.memory_calls)
    engine.invoke("one more", history, "chat-1")
    assert len(llm.memory_calls) == n + 1  # not marked as covered, so it tries again


def test_a_failing_memory_call_leaves_the_chat_working() -> None:
    llm = MemoryModel(reply="ok", fail_memory=True)
    engine = _engine(llm)
    history = _chat(engine, 12)
    assert engine.invoke("one more", history, "chat-1").answer == "ok"


def test_a_broken_store_leaves_the_chat_working() -> None:
    class Broken:
        def get(self, *a: Any, **k: Any) -> Any:
            raise RuntimeError("disk full")

        put = delete = get

    llm = MemoryModel(reply="ok")
    engine = _engine(llm, store=Broken())
    history = _chat(engine, 12)
    assert engine.invoke("one more", history, "chat-1").answer == "ok"


def test_memory_is_per_chat() -> None:
    llm = MemoryModel(reply="ok")
    store = in_memory_store()
    engine = _engine(llm, store=store)
    _chat(engine, 12, session_id="chat-1")
    assert not load_memory(store, "chat-1").is_empty()
    assert load_memory(store, "chat-2").is_empty()
    engine.invoke("hello", [], "chat-2")  # a brand-new chat must not see chat-1's facts
    assert "Priya" not in _system(llm)


def test_a_chat_without_a_session_id_gets_no_memory() -> None:
    llm = MemoryModel(reply="ok")
    engine = _engine(llm)
    history = _chat(engine, 12, session_id="")
    assert engine.invoke("more", history, "").answer == "ok" and "Summary" not in _system(llm)


# ---- streaming, checkpoints, storage ---------------------------------------------------------------------------


def test_streaming_shows_only_the_answer_not_the_memory_call() -> None:
    llm = MemoryModel(reply="the real answer")
    engine = _engine(llm)
    history = _chat(engine, 12)
    events = list(engine.stream("one more", history, "chat-1"))
    text = "".join(e["text"] for e in events if e["type"] == "token")
    assert text == "the real answer" and "summary" not in text and events[-1]["type"] == "result"


def test_memory_and_checkpoints_work_together(tmp_path: Path) -> None:
    saver = build_checkpointer(
        Settings(
            data_dir=tmp_path,
            sessions_dir=tmp_path,
            documents_dir=tmp_path,
            vector_dir=tmp_path,
            checkpointing="memory",
        )
    )
    llm = MemoryModel(reply="ok")
    engine = LangGraphEngine(
        llm,
        None,
        [],
        history_max_tokens=BUDGET,
        store=in_memory_store(),
        memory_summary=True,
        memory_facts=True,
        checkpointer=saver,
    )
    history = _chat(engine, 12)
    assert engine.invoke("one more", history, "chat-1").answer == "ok" and "Priya" in _system(llm)


def _settings(tmp_path: Path, **extra: Any) -> Settings:
    return Settings(
        data_dir=tmp_path, sessions_dir=tmp_path, documents_dir=tmp_path, vector_dir=tmp_path,
        memory_db=tmp_path / "memory.sqlite", **extra,
    )  # fmt: skip


def test_no_store_and_no_file_when_both_switches_are_off(tmp_path: Path) -> None:
    assert build_memory_store(_settings(tmp_path)) is None
    assert not (tmp_path / "memory.sqlite").exists()


def test_memory_survives_a_restart(tmp_path: Path) -> None:
    first = build_memory_store(_settings(tmp_path, memory_summary=True))
    assert first is not None
    save_memory(first, "chat-1", ChatMemory(summary="We talked about leave.", facts=["name: Priya"], covered=6))
    second = build_memory_store(_settings(tmp_path, memory_summary=True))  # a new server process, same file
    assert second is not None
    assert load_memory(second, "chat-1") == ChatMemory(
        summary="We talked about leave.", facts=["name: Priya"], covered=6
    )


def test_forget_memory_removes_only_that_chat() -> None:
    store = in_memory_store()
    save_memory(store, "chat-1", ChatMemory(summary="a", facts=["x"], covered=2))
    save_memory(store, "chat-10", ChatMemory(summary="b", facts=["y"], covered=2))
    forget_memory(store, "chat-1")
    assert load_memory(store, "chat-1").is_empty() and not load_memory(store, "chat-10").is_empty()


def test_deleting_a_chat_removes_its_memory(client: TestClient) -> None:
    session_id = client.post("/api/sessions", json={}).json()["id"]
    store = in_memory_store()
    save_memory(store, session_id, ChatMemory(summary="s", facts=["f"], covered=4))
    save_memory(store, "other-chat", ChatMemory(summary="s", facts=["f"], covered=4))
    client.app.state.components = Components(engine=_engine(), memory_store=store)  # type: ignore[attr-defined]
    assert client.delete(f"/api/sessions/{session_id}").status_code == 204
    assert load_memory(store, session_id).is_empty() and not load_memory(store, "other-chat").is_empty()


# ---- small helpers ---------------------------------------------------------------------------------------------------


def test_parse_finds_the_json_even_with_text_around_it() -> None:
    assert _parse('Sure! {"summary": "x"} hope that helps') == {"summary": "x"}
    assert _parse("no json here") is None and _parse("{oops") is None and _parse("[1]") is None


def test_facts_are_cleaned_deduplicated_and_capped() -> None:
    assert _clean_facts(["name: Priya", "NAME: priya", "  team:   Platform  ", "", None]) == [
        "name: Priya",
        "team: Platform",
    ]
    assert len(_clean_facts([f"fact {i}" for i in range(40)])) == 15
    assert all(len(f) <= 150 for f in _clean_facts(["x" * 500]))
    assert _clean_facts("not a list") == [] and _clean_facts(None) == []


def test_render_memory() -> None:
    assert render_memory(ChatMemory()) == ""
    text = render_memory(ChatMemory(summary="We discussed leave.", facts=["name: Priya", "team: Platform"]))
    assert "We discussed leave." in text and "- name: Priya" in text and "- team: Platform" in text
