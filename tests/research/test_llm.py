import pytest
from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from app.agents.research import llm as llm_module
from app.agents.research.budgets import RunBudget
from app.agents.research.errors import BudgetExceeded, LLMOutputError, LLMUnavailable
from app.agents.research.llm import LLMAccess, Throttle, extract_json, get_llm, structured_call
from app.llm.usage import UsageCounter
from tests.research.fakes import FakeLLM


class Plan(BaseModel):
    title: str
    count: int


MESSAGES = [HumanMessage("Plan it. Reply with JSON only.")]


def access_for(llm: FakeLLM, config, **kwargs) -> LLMAccess:
    return LLMAccess(config, factory=lambda role: llm, throttle=Throttle(0), **kwargs)


def test_valid_json_in_code_fences_is_parsed(config):
    llm = FakeLLM(replies=['Here you go:\n```json\n{"title": "A", "count": 2}\n```'])

    result = structured_call("planner", Plan, MESSAGES, config=config, access=access_for(llm, config))

    assert result == Plan(title="A", count=2)
    assert llm.calls == 1


def test_invalid_then_valid_reply_retries_once_and_says_why(config):
    llm = FakeLLM(replies=['{"title": "A"}', '{"title": "A", "count": 3}'])

    result = access_for(llm, config).structured_call("planner", Plan, MESSAGES)

    assert result.count == 3
    assert llm.calls == 2
    retry_prompt = llm.prompts[1]
    assert isinstance(retry_prompt[-1], HumanMessage)  # Gemini drops a SystemMessage that is not first
    assert "Your last reply was invalid" in retry_prompt[-1].text and "count" in retry_prompt[-1].text


def test_three_invalid_replies_raise_llm_output_error(config):
    llm = FakeLLM(replies=["nope", "{bad json}", '{"title": 1}'])

    with pytest.raises(LLMOutputError):
        access_for(llm, config).structured_call("planner", Plan, MESSAGES, retries=2)
    assert llm.calls == 3


def test_a_model_without_structured_output_is_called_plainly(config):
    class PlainOnly(FakeLLM):
        def with_structured_output(self, schema, **kwargs):
            raise NotImplementedError

    llm = PlainOnly(replies=['text before {"title": "B", "count": 1} text after'])

    assert access_for(llm, config).structured_call("cheap", Plan, MESSAGES).title == "B"


def test_a_provider_outage_raises_llm_unavailable_without_its_message(config):
    llm = FakeLLM(replies=[Exception, ConnectionError("api_key=sk-secret refused")])

    with pytest.raises(LLMUnavailable) as caught:
        access_for(llm, config).structured_call("writer", Plan, MESSAGES)
    assert "sk-secret" not in caught.value.message


def test_throttle_spaces_calls(clock):
    throttle = Throttle(rpm=30, clock=clock)  # one call every 2 seconds

    throttle.acquire()
    throttle.acquire()
    throttle.acquire()

    assert clock.slept == [0.0, 2.0, 2.0]


def test_throttle_gives_up_after_a_long_wait(clock):
    throttle = Throttle(rpm=1, clock=clock, max_wait=30)
    throttle.acquire()

    with pytest.raises(LLMUnavailable):
        throttle.acquire()  # the next slot is 60 s away


def test_every_call_counts_against_the_llm_budget(config):
    small = config.with_overrides(max_llm_calls=2)
    budget = RunBudget("r1", small)
    llm = FakeLLM(replies=['{"title": "A", "count": 1}'] * 3)
    access = access_for(llm, small)

    access.structured_call("planner", Plan, MESSAGES, budget=budget)
    access.structured_call("planner", Plan, MESSAGES, budget=budget)
    with pytest.raises(BudgetExceeded):
        access.structured_call("planner", Plan, MESSAGES, budget=budget)
    assert llm.calls == 2  # the third call was never made


def test_usage_totals_add_up(config):
    usage = UsageCounter()
    llm = FakeLLM(replies=['{"title": "A"}', '{"title": "A", "count": 1}'])

    access_for(llm, config).structured_call("planner", Plan, MESSAGES, usage=usage)

    assert usage.as_metrics() == {"llm_calls": 2, "input_tokens": 200, "output_tokens": 40}


def test_roles_fall_back_to_the_default_model(config, monkeypatch):
    built = []
    monkeypatch.setattr(llm_module.provider, "get_llm", lambda: "default-model")
    monkeypatch.setattr(llm_module.provider, "spare_provider", lambda name, cfg: None)  # no spare: the plain model
    monkeypatch.setattr(
        llm_module.provider, "get_chat_model", lambda name, cfg: built.append((name, cfg.groq_model)) or "role-model"
    )

    assert get_llm("writer", config) == "default-model"
    assert get_llm("writer", config.with_overrides(llm_writer="groq/small-model")) == "role-model"
    assert get_llm("cheap", config.with_overrides(llm_default="groq/fast-model")) == "role-model"
    assert built == [("groq", "small-model"), ("groq", "fast-model")]
    with pytest.raises(ValueError, match="role"):
        get_llm("poet", config)
    with pytest.raises(ValueError, match="RA_LLM_WRITER"):
        get_llm("writer", config.with_overrides(llm_writer="openai-only"))


def test_extract_json_finds_the_object():
    assert extract_json('Sure! {"a": {"b": 1}} Hope that helps.') == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_a_role_model_gets_the_other_provider_as_spare_and_retries_once(config, monkeypatch):
    built, wrapped = [], []
    monkeypatch.setattr(llm_module.provider, "spare_provider", lambda name, cfg: "gemini")
    monkeypatch.setattr(
        llm_module.provider, "get_chat_model",
        lambda name, cfg, max_retries=None, timeout=None: built.append((name, max_retries)) or f"model:{name}",
    )  # fmt: skip
    monkeypatch.setattr(
        llm_module.provider, "with_fallback",
        lambda primary, spare, a, b, **_: wrapped.append((primary, spare)) or "both",
    )  # fmt: skip
    assert get_llm("writer", config.with_overrides(llm_writer="groq/openai/gpt-oss-20b")) == "both"
    assert built == [("groq", llm_module.provider.SPARE_RETRIES), ("gemini", None)]
    assert wrapped == [("model:groq", "model:gemini")]
