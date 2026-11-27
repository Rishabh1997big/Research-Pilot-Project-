"""With a spare provider configured, the chat's primary model does not retry: it hands over to the spare at once."""

from __future__ import annotations

from typing import Any

import pytest

from app.chatbot.chat import llm as chat_llm
from app.llm import provider


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int | None]] = []

    def __call__(self, name: str, temperature: float = 0.0, max_retries: int | None = None, **_: Any) -> str:
        self.calls.append((name, max_retries))
        return f"model:{name}"


@pytest.fixture()
def rec(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr(chat_llm, "get_chat_model", recorder)
    monkeypatch.setattr(chat_llm.team_settings, "llm_provider", "groq")
    return recorder


def test_with_a_spare_the_primary_does_not_retry_and_the_spare_keeps_full_retries(
    rec: Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_llm, "is_configured", lambda p: True)
    assert chat_llm.get_llm() == "model:groq"
    assert chat_llm.CHAT_RETRIES_WITH_SPARE == 0
    assert ("groq", 0) in rec.calls
    assert ("gemini", None) in rec.calls  # building the check for a spare; its own retries are the default


def test_alone_the_primary_keeps_the_full_retries(rec: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_llm, "is_configured", lambda p: p == "groq")
    chat_llm.get_llm()
    assert rec.calls[-1] == ("groq", None)


def test_the_fallback_model_uses_the_default_retries(rec: Recorder, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_llm, "is_configured", lambda p: True)
    assert chat_llm.get_fallback_llm() == "model:gemini"
    assert rec.calls == [("gemini", None)]


def test_a_missing_primary_key_still_gives_the_plain_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_llm, "is_configured", lambda p: False)
    monkeypatch.setattr(chat_llm.team_settings, "llm_provider", "groq")
    with pytest.raises(ValueError, match="GROQ_API_KEY"):
        chat_llm.get_llm()


def test_the_shared_provider_layer_defaults_are_unchanged() -> None:
    assert provider.MAX_RETRIES == 3
    import inspect

    assert inspect.signature(provider.get_chat_model).parameters["max_retries"].default is None
