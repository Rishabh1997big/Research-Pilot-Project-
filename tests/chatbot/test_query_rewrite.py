"""Phase 3: optional rewrite of follow-up questions. Off by default; tested here with a fake model (no real answers)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from app.chatbot.chat.engine import REWRITE_MAX_CHARS, LangGraphEngine, get_engine
from app.chatbot.config import get_settings
from app.chatbot.models import Message
from tests.chatbot.fakes import FakeChatModel, StaticRetriever, make_chunk

HISTORY = [
    Message(role="user", content="What is the hotel rate cap in New York?"),
    Message(role="assistant", content="It is 260 USD per night."),
]


def _engine(reply: str, **kwargs: Any) -> tuple[LangGraphEngine, StaticRetriever, FakeChatModel]:
    llm, retriever = FakeChatModel(reply=reply), StaticRetriever([make_chunk("a chunk")])
    return LangGraphEngine(llm, retriever, [], **kwargs), retriever, llm


def test_off_by_default_the_newest_message_is_searched_as_it_is() -> None:
    engine, retriever, llm = _engine("REWRITTEN")
    engine.invoke("And in other cities?", HISTORY, "s1")
    assert retriever.queries == ["And in other cities?"] and len(llm.calls) == 1  # no extra AI call


def test_on_the_follow_up_is_rewritten_using_the_earlier_conversation() -> None:
    engine, retriever, llm = _engine("hotel rate cap in other cities", rewrite_queries=True)
    engine.invoke("And in other cities?", HISTORY, "s1")
    assert retriever.queries == ["hotel rate cap in other cities"]
    rewrite_prompt = "\n".join(str(m.content) for m in llm.calls[0])
    assert "hotel rate cap in New York" in rewrite_prompt and "And in other cities?" in rewrite_prompt
    assert len(llm.calls) == 2  # one call to rewrite, one to answer


def test_on_but_a_first_message_needs_no_rewrite_and_costs_no_call() -> None:
    engine, retriever, llm = _engine("REWRITTEN", rewrite_queries=True)
    engine.invoke("What is the hotel cap?", [], "s1")
    assert retriever.queries == ["What is the hotel cap?"] and len(llm.calls) == 1


def test_a_useless_rewrite_falls_back_to_the_original_message() -> None:
    for bad in ["", "x" * (REWRITE_MAX_CHARS + 1)]:
        engine, retriever, _ = _engine(bad, rewrite_queries=True)
        engine.invoke("And in other cities?", HISTORY, "s1")
        assert retriever.queries == ["And in other cities?"]


def test_quotes_around_the_rewrite_are_removed() -> None:
    engine, retriever, _ = _engine('"hotel cap in other cities"', rewrite_queries=True)
    engine.invoke("And in other cities?", HISTORY, "s1")
    assert retriever.queries == ["hotel cap in other cities"]


def test_a_failing_ai_call_does_not_break_the_chat() -> None:
    class Boom(FakeChatModel):
        def _generate(self, *args: Any, **kwargs: Any) -> Any:
            if len(self.calls) == 0:
                self.calls.append([])
                raise RuntimeError("model unavailable")
            return super()._generate(*args, **kwargs)

    retriever = StaticRetriever([make_chunk("a chunk")])
    engine = LangGraphEngine(Boom(reply="answer"), retriever, [], rewrite_queries=True)
    result = engine.invoke("And in other cities?", HISTORY, "s1")
    assert retriever.queries == ["And in other cities?"] and result.answer == "answer"


@pytest.fixture
def rewrite_setting(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def use(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("QUERY_REWRITE", raising=False)
        else:
            monkeypatch.setenv("QUERY_REWRITE", value)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def test_get_engine_reads_the_setting(rewrite_setting: Any) -> None:
    build = lambda: get_engine(llm=FakeChatModel(), retriever=StaticRetriever([]), tools=[])  # noqa: E731
    rewrite_setting(None)
    assert build().rewrite_queries is False  # type: ignore[attr-defined]  # off by default
    rewrite_setting("true")
    assert build().rewrite_queries is True  # type: ignore[attr-defined]
