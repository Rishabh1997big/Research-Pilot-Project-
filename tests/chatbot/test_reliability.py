"""Task T12: when the primary AI service fails, the chat engine answers with the fallback model."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.chatbot import errors
from app.chatbot.chat import llm as llm_module
from app.chatbot.chat.engine import LangGraphEngine, get_engine
from app.chatbot.deps import Components, get_components
from app.chatbot.tools import get_tools
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel, StaticRetriever, make_chunk


class RateLimitError(Exception): ...


class AuthenticationError(Exception): ...


class DownLLM(FakeChatModel):
    """Every call fails, like an AI service that is down."""

    failure: Any = None
    attempts: int = 0

    def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
        self.attempts += 1
        raise self.failure or RateLimitError("rate limited")


def _engine(primary: Any, fallback: Any = None, tools: list[Any] | None = None) -> LangGraphEngine:
    chunk = make_chunk("Leave is 24 days.", source="leave.md")
    return LangGraphEngine(primary, StaticRetriever([chunk]), tools or [], fallback_llm=fallback)


def test_the_fallback_answers_when_the_primary_fails(caplog: pytest.LogCaptureFixture) -> None:
    primary, backup = DownLLM(), FakeChatModel(reply="From the backup.")
    with caplog.at_level(logging.WARNING):
        result = _engine(primary, backup).invoke("How much leave?", [], "s1")
    assert result.answer == "From the backup." and result.sources and primary.attempts == 1
    assert "answering with the fallback model" in caplog.text and "RateLimitError" in caplog.text
    assert "rate limited" not in caplog.text, "only the error type is logged, not its text"


def test_the_primary_is_used_when_it_works_and_the_fallback_is_never_called() -> None:
    primary, backup = FakeChatModel(reply="Primary."), FakeChatModel(reply="Backup.")
    assert _engine(primary, backup).invoke("How much leave?", [], "s1").answer == "Primary."
    assert backup.calls == []


def test_streaming_uses_the_fallback_too() -> None:
    events = list(_engine(DownLLM(), FakeChatModel(reply="Backup.")).stream("How much leave?", [], "s1"))
    assert events[-1]["type"] == "result" and events[-1]["result"].answer == "Backup."
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Backup."


def test_tools_work_through_the_fallback() -> None:
    backup = FakeChatModel(reply="DONE", tool_name="calculator", tool_args={"expression": "6 * 7"})
    result = _engine(DownLLM(), backup, get_tools()).invoke(f"{TOOL_TRIGGER} 6 times 7?", [], "s1")
    assert result.answer == "DONE | tool said: 42"
    assert "calculator" in backup.bound_tools


def test_without_a_fallback_the_failure_is_raised_as_before() -> None:
    with pytest.raises(RateLimitError):
        _engine(DownLLM()).invoke("How much leave?", [], "s1")


def test_both_failing_gives_the_friendly_message_through_the_api(client: TestClient) -> None:
    engine = _engine(DownLLM(failure=RateLimitError("secret-1")), DownLLM(failure=AuthenticationError("secret-2")))
    client.app.dependency_overrides[get_components] = lambda: Components(engine=engine)  # type: ignore[attr-defined]
    sid = client.post("/api/sessions", json={"title": "t"}).json()["id"]
    content = client.post(f"/api/sessions/{sid}/messages", json={"content": "hello"}).json()["assistant_message"][
        "content"
    ]
    assert "code E_" in content and "ref " in content
    for forbidden in ("secret-1", "secret-2", "RateLimitError", "AuthenticationError"):
        assert forbidden not in content
    assert f"code {errors.E_LLM_RATE_LIMIT}" in content, "LangChain raises the primary's error when both fail"


def test_get_engine_takes_the_fallback_from_the_team_layer(monkeypatch: pytest.MonkeyPatch) -> None:
    backup = FakeChatModel(reply="Backup.")
    monkeypatch.setattr("app.chatbot.chat.engine.get_llm", lambda: DownLLM())
    monkeypatch.setattr("app.chatbot.chat.engine.get_fallback_llm", lambda: backup)
    engine = get_engine(retriever=StaticRetriever([make_chunk("Leave is 24 days.")]), tools=[])
    assert engine.invoke("How much leave?", [], "s1").answer == "Backup."


def test_get_engine_with_an_injected_model_adds_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.chatbot.chat.engine.get_fallback_llm", lambda: pytest.fail("must not be asked"))
    engine = get_engine(llm=FakeChatModel(reply="Injected."), retriever=StaticRetriever([]), tools=[])
    assert engine.invoke("hello", [], "s1").answer


def test_get_fallback_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    class Team:
        llm_provider = "groq"

    built: list[str] = []
    monkeypatch.setattr(llm_module, "team_settings", Team())
    monkeypatch.setattr(llm_module, "is_configured", lambda provider: True)
    monkeypatch.setattr(
        llm_module, "get_chat_model", lambda provider, temperature=0.0: built.append(provider) or provider
    )
    assert llm_module.get_fallback_llm() == "gemini" and built == ["gemini"]
    # only Gemini configured: Gemini becomes the primary model, so there is no spare (not Gemini twice)
    monkeypatch.setattr(llm_module, "is_configured", lambda provider: provider == "gemini")
    assert llm_module.get_fallback_llm() is None
    monkeypatch.setattr(llm_module, "is_configured", lambda provider: False)
    assert llm_module.get_fallback_llm() is None


def test_get_fallback_llm_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(provider: str, temperature: float = 0.0) -> Any:
        raise RuntimeError("bad key")

    monkeypatch.setattr(llm_module, "is_configured", lambda provider: True)
    monkeypatch.setattr(llm_module, "get_chat_model", explode)
    assert llm_module.get_fallback_llm() is None


def test_get_llm_names_the_missing_env_values(monkeypatch: pytest.MonkeyPatch) -> None:
    class Team:
        llm_provider = "gemini"

    monkeypatch.setattr(llm_module, "team_settings", Team())
    monkeypatch.setattr(llm_module, "is_configured", lambda provider: False)
    with pytest.raises(ValueError, match="GEMINI_API_KEY or GEMINI_MODEL"):
        llm_module.get_llm()


def test_a_primary_that_keeps_failing_is_skipped_by_later_questions() -> None:
    primary, backup = DownLLM(), FakeChatModel(reply="From the backup.")
    engine = _engine(primary, backup)
    for turn in range(4):
        assert engine.invoke("How much leave?", [], f"s{turn}").answer == "From the backup."
    assert primary.attempts == 2, "after two failures the chat stops waiting on the broken service"


def test_a_primary_that_works_is_never_skipped() -> None:
    primary, backup = FakeChatModel(reply="Primary."), FakeChatModel(reply="Backup.")
    engine = _engine(primary, backup)
    for turn in range(4):
        assert engine.invoke("How much leave?", [], f"s{turn}").answer == "Primary."
    assert backup.calls == []


def test_streaming_still_works_once_the_primary_is_skipped() -> None:
    primary = DownLLM()
    engine = _engine(primary, FakeChatModel(reply="Backup."))
    engine.invoke("How much leave?", [], "s1")
    engine.invoke("How much leave?", [], "s2")  # two failures: the primary is now skipped
    events = list(engine.stream("How much leave?", [], "s3"))
    assert events[-1]["type"] == "result" and events[-1]["result"].answer == "Backup."
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Backup."
    assert primary.attempts == 2
