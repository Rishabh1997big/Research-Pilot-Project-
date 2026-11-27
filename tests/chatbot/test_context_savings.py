"""Phase 2: fewer tokens per turn. Chunks are filtered by score, and old conversation is kept within a budget."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.chatbot.chat.engine import LangGraphEngine, _filter_hits, _trim_history, get_engine
from app.chatbot.config import get_settings
from app.chatbot.models import Message, RetrievedChunk
from tests.chatbot.fakes import FakeChatModel, StaticRetriever, make_chunk


def _hits(*scores: float) -> list[RetrievedChunk]:
    return [RetrievedChunk(chunk=make_chunk(f"chunk {i}", position=i), score=s) for i, s in enumerate(scores)]


def test_filter_off_keeps_everything() -> None:
    hits = _hits(0.9, 0.5, 0.1)
    assert _filter_hits(hits, min_score=0.0, score_margin=0.0) == hits
    assert _filter_hits([], min_score=0.5, score_margin=0.1) == []


def test_margin_keeps_only_chunks_close_to_the_best() -> None:
    kept = _filter_hits(_hits(0.80, 0.75, 0.60, 0.40), min_score=0.0, score_margin=0.10)
    assert [h.chunk.text for h in kept] == ["chunk 0", "chunk 1"]


def test_min_score_sends_nothing_when_even_the_best_is_weak() -> None:
    assert _filter_hits(_hits(0.52, 0.50), min_score=0.55, score_margin=0.0) == []
    assert len(_filter_hits(_hits(0.60, 0.50), min_score=0.55, score_margin=0.0)) == 2  # the best clears the bar


def _chat(n: int) -> list[Any]:
    """n question/answer pairs, then the newest question."""
    out: list[Any] = []
    for i in range(n):
        out += [HumanMessage(content=f"question {i} " + "x" * 200), AIMessage(content=f"answer {i} " + "y" * 200)]
    return out + [HumanMessage(content="newest question")]


def test_history_budget_off_changes_nothing() -> None:
    messages = _chat(10)
    assert _trim_history(messages, 0) == messages


def test_history_keeps_the_newest_messages_and_starts_on_a_question() -> None:
    kept = _trim_history(_chat(10), max_tokens=300)
    assert kept[-1].content == "newest question"
    assert 1 < len(kept) < 21
    assert isinstance(kept[0], HumanMessage)  # never starts with an answer whose question was cut
    assert "question 9" in str(kept[-3].content) and "question 0" not in "".join(str(m.content) for m in kept)


def test_the_current_turn_is_never_cut_even_over_budget() -> None:
    turn = [
        HumanMessage(content="calc " + "z" * 2000),
        AIMessage(content="", tool_calls=[{"name": "calculator", "args": {}, "id": "c1"}]),
        ToolMessage(content="42", tool_call_id="c1"),
    ]
    kept = _trim_history([*_chat(3)[:-1], *turn], max_tokens=50)
    assert kept == turn  # all earlier messages go, the whole current turn (with the tool step) stays


def test_short_chat_is_untouched_by_a_big_budget() -> None:
    messages = _chat(2)
    assert _trim_history(messages, max_tokens=5000) == messages


def _engine(llm: FakeChatModel, chunks: list[Any], **savings: Any) -> LangGraphEngine:
    return LangGraphEngine(llm, StaticRetriever(chunks), [], **savings)


def test_engine_with_savings_off_sends_everything() -> None:
    chunks = [make_chunk(f"fact number {i}", position=i) for i in range(3)]
    llm = FakeChatModel()
    history = [Message(role="user", content="old question"), Message(role="assistant", content="old answer")]
    result = _engine(llm, chunks).invoke("new question", history, "s1")
    sent = llm.prompt_text()
    assert all(f"fact number {i}" in sent for i in range(3)) and "old question" in sent
    assert len(result.sources) == 3


def test_engine_drops_chunks_far_below_the_best_and_reports_only_what_it_sent() -> None:
    chunks = [make_chunk(t, position=i) for i, t in enumerate(["close one", "close two", "far away"])]
    retriever = StaticRetriever(chunks)  # scores 1.0, 0.9, 0.8
    llm = FakeChatModel()
    result = LangGraphEngine(llm, retriever, [], score_margin=0.15).invoke("q", [], "s1")
    assert "close one" in llm.prompt_text() and "close two" in llm.prompt_text() and "far away" not in llm.prompt_text()
    assert [s.chunk_id for s in result.sources] == [chunks[0].id, chunks[1].id]  # the sources match what was sent


def test_engine_sends_no_context_and_no_rag_instructions_for_a_weak_match() -> None:
    llm = FakeChatModel()
    result = LangGraphEngine(llm, StaticRetriever([make_chunk("unrelated")]), [], min_score=1.5).invoke("hi", [], "s1")
    assert "unrelated" not in llm.prompt_text() and "Context:" not in llm.prompt_text()
    assert result.sources == []


def test_engine_trims_old_history_but_keeps_the_system_message_and_new_question() -> None:
    llm = FakeChatModel()
    history = [
        Message(role="user" if i % 2 == 0 else "assistant", content=f"message {i} " + "w" * 300) for i in range(40)
    ]
    _engine(llm, [], history_max_tokens=400).invoke("the new question", history, "s1")
    sent = llm.calls[-1]
    assert isinstance(sent[0], SystemMessage) and sent[-1].content == "the new question"
    text = "\n".join(str(m.content) for m in sent)
    assert "message 39" in text and "message 0 " not in text
    assert len(sent) < 15


@pytest.fixture
def settings_from_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def use(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def test_get_engine_reads_the_three_settings_from_the_environment(settings_from_env: Any) -> None:
    settings_from_env(MIN_SCORE="0.6", SCORE_MARGIN="0.2", HISTORY_MAX_TOKENS="1234")
    engine = get_engine(llm=FakeChatModel(), retriever=StaticRetriever([]), tools=[])
    assert (engine.min_score, engine.score_margin, engine.history_max_tokens) == (0.6, 0.2, 1234)  # type: ignore[attr-defined]


def test_defaults_are_margin_and_history_on_min_score_off(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MIN_SCORE", "SCORE_MARGIN", "HISTORY_MAX_TOKENS"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    try:
        s = get_settings()
        assert (s.min_score, s.score_margin, s.history_max_tokens) == (0.0, 0.10, 2000)
    finally:
        get_settings.cache_clear()
