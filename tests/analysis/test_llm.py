"""D1 (A0): the analysis agent's AI adapter (fake model, no network, no keys)."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agents.analysis import llm as analysis_llm
from app.agents.analysis.llm import LLMOutputError, LLMUnavailable, model_name, structured_call
from app.agents.analysis.prompts import SYSTEM_PROMPT
from app.agents.analysis.schema import SectionSentiment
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
