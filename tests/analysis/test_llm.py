"""D1 (A0): the analysis agent's AI adapter (fake model, no network, no keys)."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agents.analysis import llm as analysis_llm
from app.agents.analysis.llm import (
    CallInfo,
    LLMNotConfigured,
    LLMOutputError,
    LLMRequestRejected,
    LLMUnavailable,
    answered_by,
    model_name,
    structured_call,
)
from app.agents.analysis.prompts import SYSTEM_PROMPT
from app.agents.analysis.schema import SectionSentiment
from app.agents.research import llm as research_llm
from app.llm import provider
from app.llm.pacing import MAX_WAIT_SECONDS
from tests.chatbot.fakes import FakeChatModel

GOOD = (
    '{"section_id": "s1", "label": "positive", "confidence": 0.9, "justification": "Growth.", '
    '"evidence_source_ids": [1]}'
)


class ScriptedModel(FakeChatModel):
    """FakeChatModel that gives the scripted replies in order (then repeats the last one)."""

    replies: list[str] = Field(default_factory=list)

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        text = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


class BrokenModel(FakeChatModel):
    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        raise ConnectionError("provider down: secret details")


def test_valid_reply_is_returned_as_the_schema():
    model = FakeChatModel(reply=GOOD)
    result = structured_call("Judge section s1.", SectionSentiment, llm=model)
    assert result == SectionSentiment.model_validate_json(GOOD)
    assert len(model.calls) == 1
    assert model.calls[0][0].content == SYSTEM_PROMPT
    assert model.calls[0][-1].content == "Judge section s1."


def test_json_inside_a_code_fence_and_text_is_found():
    model = FakeChatModel(reply=f"Here you are:\n```json\n{GOOD}\n```\nDone.")
    assert structured_call("p", SectionSentiment, llm=model).label == "positive"


def test_invalid_reply_is_retried_once_with_the_problem():
    model = ScriptedModel(replies=["not json", GOOD])
    assert structured_call("p", SectionSentiment, llm=model).confidence == 0.9
    assert len(model.calls) == 2
    assert "Your last reply was invalid" in str(model.calls[1][-1].content)


def test_reply_breaking_the_schema_is_retried_with_the_field_named():
    too_sure = GOOD.replace("0.9", "1.5")
    model = ScriptedModel(replies=[too_sure, GOOD])
    structured_call("p", SectionSentiment, llm=model)
    assert "confidence" in str(model.calls[1][-1].content)


def test_still_invalid_after_one_retry_raises_output_error():
    model = FakeChatModel(reply="no json here")
    with pytest.raises(LLMOutputError) as caught:
        structured_call("p", SectionSentiment, llm=model)
    assert len(model.calls) == 2
    assert caught.value.code == "E_LLM_UNAVAILABLE"


def test_provider_failure_raises_unavailable_without_its_text():
    model = BrokenModel()
    with pytest.raises(LLMUnavailable) as caught:
        structured_call("p", SectionSentiment, llm=model)
    assert len(model.calls) == 1
    assert "secret" not in caught.value.message


def test_default_model_comes_from_the_team_layer_at_temperature_zero(monkeypatch):
    seen: dict[str, float] = {}
    model = FakeChatModel(reply=GOOD)

    def fake_get_llm(temperature: float = 0.0, **_: Any):
        seen["temperature"] = temperature
        return model

    monkeypatch.setattr(analysis_llm.provider, "get_llm", fake_get_llm)
    structured_call("p", SectionSentiment)
    assert seen == {"temperature": 0.0}
    assert len(model.calls) == 1


def test_model_name_never_raises(monkeypatch):
    def broken() -> str:
        raise RuntimeError("no provider configured")

    monkeypatch.setattr(analysis_llm.provider, "active_provider", broken)
    assert model_name() == "unknown"
    assert isinstance(model_name(FakeChatModel()), str)


# Review fixes: missing key, permanent vs passing errors, pacing, the model that really answered, shared helpers.


class RateLimitError(Exception):
    """Named like the provider SDKs' rate limit error (app.llm.health reads the class name)."""


class BadRequestError(Exception):
    """Named like the provider SDKs' error for a request they refuse (for example a text that is too long)."""


class RaisingModel(FakeChatModel):
    error: Any = None

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        raise self.error


class MetaModel(FakeChatModel):
    """Answers GOOD with the response metadata a real provider adds."""

    meta: dict = Field(default_factory=dict)

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        message = AIMessage(content=GOOD, response_metadata=self.meta)
        return ChatResult(generations=[ChatGeneration(message=message)])


class CountingThrottle:
    def __init__(self) -> None:
        self.calls = 0

    def acquire(self) -> None:
        self.calls += 1


def test_missing_key_is_caught_as_unavailable(monkeypatch):
    def no_key(**_: Any):
        raise provider.LLMConfigError("GROQ_API_KEY is not set")

    monkeypatch.setattr(analysis_llm.provider, "get_llm", no_key)
    with pytest.raises(LLMUnavailable) as caught:
        structured_call("p", SectionSentiment)
    assert isinstance(caught.value, LLMNotConfigured)
    assert caught.value.code == "E_LLM_NOT_CONFIGURED"
    assert "GROQ_API_KEY" not in caught.value.message and "try again" not in caught.value.message


def test_missing_key_with_the_real_provider_layer(monkeypatch):
    """No mock of get_llm: the team layer itself refuses to build a model without keys."""
    from app.config import settings

    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    with pytest.raises(LLMNotConfigured):
        structured_call("p", SectionSentiment)


def test_rate_limit_is_unavailable_try_again_later():
    with pytest.raises(LLMUnavailable) as caught:
        structured_call("p", SectionSentiment, llm=RaisingModel(error=RateLimitError("429")))
    assert type(caught.value) is LLMUnavailable
    assert "try again later" in caught.value.message


def test_rejected_request_is_not_called_temporary():
    model = RaisingModel(error=BadRequestError("context length exceeded: secret details"))
    with pytest.raises(LLMOutputError) as caught:
        structured_call("p", SectionSentiment, llm=model)
    assert isinstance(caught.value, LLMRequestRejected)
    assert not isinstance(caught.value, LLMUnavailable)
    assert caught.value.code == "E_LLM_REJECTED"
    assert "try again later" not in caught.value.message and "secret" not in caught.value.message
    assert len(model.calls) == 1  # never retried


def test_every_call_waits_for_the_throttle():
    throttle = CountingThrottle()
    structured_call("p", SectionSentiment, llm=ScriptedModel(replies=["bad", GOOD]), throttle=throttle)
    assert throttle.calls == 2


def test_default_throttle_is_the_research_agents_shared_one(monkeypatch):
    monkeypatch.setenv("RA_LLM_RPM", "12")
    throttle = analysis_llm._default_throttle()
    assert throttle.rpm == 12
    assert throttle is research_llm.shared_throttle(12)  # research and analysis share one budget
    monkeypatch.setenv("RA_LLM_RPM", "-5")  # broken setting: no crash, the provider limits still apply
    assert analysis_llm._default_throttle().rpm == 0


def test_bare_model_is_paced_by_the_provider_limits(monkeypatch):
    taken: list[tuple[str, int]] = []
    monkeypatch.setattr(analysis_llm.PACER, "take", lambda key, tokens, **_: taken.append((key, tokens)) or 0.0)
    structured_call("p", SectionSentiment, llm=MetaModel(), throttle=CountingThrottle())
    assert len(taken) == 1 and taken[0][1] > 0


def test_model_with_a_spare_is_not_paced_twice(monkeypatch):
    taken: list[str] = []
    monkeypatch.setattr(analysis_llm.PACER, "take", lambda key, tokens, **_: taken.append(key) or 0.0)
    wrapped = provider.with_fallback(MetaModel(), MetaModel(), "groq", "gemini", fallback_key="gemini/x")
    structured_call("p", SectionSentiment, llm=wrapped, throttle=CountingThrottle())
    assert taken == []  # the spare wrapper paces itself (app.llm.pacing)


def test_pacing_for_real_with_a_low_limit(monkeypatch):
    """The team pacer really holds back a bare model's second call when its per-minute limit is used up."""
    now = [1000.0]
    waits: list[float] = []

    def sleep(seconds: float) -> None:  # a fake clock: sleeping moves time on, no real waiting
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(analysis_llm.PACER, "_limits", lambda key: (1, 0))
    monkeypatch.setattr(analysis_llm.PACER, "_clock", lambda: now[0])
    monkeypatch.setattr(analysis_llm.PACER, "_sleep", sleep)
    model = MetaModel()
    structured_call("p", SectionSentiment, llm=model, throttle=CountingThrottle())
    structured_call("p", SectionSentiment, llm=model, throttle=CountingThrottle())
    assert len(model.calls) == 2
    assert sum(waits) == pytest.approx(MAX_WAIT_SECONDS)  # held back, then sent (the team pacer's rule)


def test_info_names_the_model_that_answered():
    info = CallInfo()
    model = MetaModel(meta={"model_name": "openai/gpt-oss-20b", "model_provider": "groq"})
    structured_call("p", SectionSentiment, llm=model, info=info, throttle=CountingThrottle())
    assert info.model == "groq/openai/gpt-oss-20b"


def test_info_names_the_spare_when_the_spare_answered():
    info = CallInfo()
    primary = RaisingModel(error=RateLimitError("429"))
    spare = MetaModel(meta={"model_name": "models/gemini-2.5-flash", "model_provider": "google_genai"})
    wrapped = provider.with_fallback(primary, spare, "groq", "gemini", health_key="groq/openai/gpt-oss-20b")
    structured_call("p", SectionSentiment, llm=wrapped, info=info, throttle=CountingThrottle())
    assert len(primary.calls) == 1
    assert info.model == "gemini/gemini-2.5-flash"


@pytest.mark.parametrize(
    "meta, name",
    [
        ({"model_name": "openai/gpt-oss-20b", "model_provider": "groq"}, "groq/openai/gpt-oss-20b"),
        ({"model_name": "gemini-2.5-flash"}, "gemini/gemini-2.5-flash"),
        ({"model": "some-model"}, "some-model"),
        ({}, ""),
    ],
)
def test_answered_by(meta, name):
    assert answered_by(AIMessage(content="x", response_metadata=meta)) == name


def test_info_falls_back_to_the_configured_name_when_the_reply_does_not_say():
    info = CallInfo()
    structured_call("p", SectionSentiment, llm=FakeChatModel(reply=GOOD), info=info, throttle=CountingThrottle())
    assert info.model == model_name(FakeChatModel())


def test_helpers_are_the_research_agents_own():
    assert analysis_llm.PARSE_ERRORS is research_llm.PARSE_ERRORS
    assert analysis_llm.retry_note is research_llm._retry_note
    assert analysis_llm.extract_json is research_llm.extract_json


def test_retry_note_is_worded_like_the_research_agents():
    model = ScriptedModel(replies=[GOOD.replace("0.9", "1.5"), GOOD])
    structured_call("p", SectionSentiment, llm=model, throttle=CountingThrottle())
    try:
        SectionSentiment.model_validate_json(GOOD.replace("0.9", "1.5"))
    except Exception as exc:
        expected = research_llm._retry_note(exc)[0].content
    assert model.calls[1][-1].content == expected
