import logging

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.runnables import RunnableWithFallbacks
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from pydantic import BaseModel

from app.config import Settings
from app.llm.provider import LLMConfigError, get_chat_model, get_llm, get_structured_llm, with_fallback
from app.observability import run_config


def make_settings(**values) -> Settings:
    base = {
        "llm_provider": "groq",
        "groq_api_key": "",
        "groq_model": "",
        "gemini_api_key": "",
        "gemini_model": "",
    }
    return Settings(_env_file=None, **{**base, **values})


GROQ = {"groq_api_key": "test-groq-key", "groq_model": "test-groq-model"}
GEMINI = {"gemini_api_key": "test-gemini-key", "gemini_model": "test-gemini-model"}


def test_builds_the_chosen_provider():
    assert isinstance(get_chat_model("groq", cfg=make_settings(**GROQ)), ChatGroq)
    assert isinstance(get_chat_model("gemini", cfg=make_settings(**GEMINI)), ChatGoogleGenerativeAI)


def test_one_provider_means_no_fallback():
    llm = get_llm(cfg=make_settings(**GROQ))

    assert isinstance(llm, ChatGroq)


def test_other_provider_becomes_fallback_when_configured():
    llm = get_llm(cfg=make_settings(**GROQ, **GEMINI))

    assert isinstance(llm, RunnableWithFallbacks)
    assert isinstance(llm.runnable.bound, ChatGroq)
    assert isinstance(llm.fallbacks[0], ChatGoogleGenerativeAI)


def test_gemini_can_be_primary():
    llm = get_llm(cfg=make_settings(llm_provider="gemini", **GROQ, **GEMINI))

    assert isinstance(llm.runnable.bound, ChatGoogleGenerativeAI)
    assert isinstance(llm.fallbacks[0], ChatGroq)


def test_only_the_other_provider_configured_uses_it():
    # LLM_PROVIDER still says groq (the example .env), but only the Gemini key is filled in
    assert isinstance(get_llm(cfg=make_settings(**GEMINI)), ChatGoogleGenerativeAI)


def test_no_provider_configured_gives_a_clear_error():
    with pytest.raises(LLMConfigError, match="GROQ_API_KEY"):
        get_llm(cfg=make_settings())


def test_the_provider_name_is_not_case_sensitive():
    assert make_settings(llm_provider=" Gemini ").llm_provider == "gemini"


class Answer(BaseModel):
    text: str


def test_structured_llm_keeps_the_fallback():
    llm = get_structured_llm(Answer, cfg=make_settings(**GROQ, **GEMINI))

    assert isinstance(llm, RunnableWithFallbacks)
    assert len(llm.fallbacks) == 1


def test_groq_structured_output_uses_json_schema():
    # Tool calling (LangChain's default) made gpt-oss models reply in prose instead of calling the tool.
    llm = get_structured_llm(Answer, cfg=make_settings(**GROQ))

    assert llm.first.kwargs["response_format"]["type"] == "json_schema"


class BrokenChatModel(BaseChatModel):
    """Fails every call, like a provider that is rate limited or down."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise RuntimeError("rate limit reached")

    @property
    def _llm_type(self) -> str:
        return "broken"


def test_fallback_answers_and_logs_why_the_primary_failed(caplog):
    llm = with_fallback(BrokenChatModel(), GenericFakeChatModel(messages=iter(["pong"])), "groq", "gemini")

    with caplog.at_level(logging.WARNING, logger="app.llm.provider"):
        reply = llm.invoke("ping")

    assert reply.text == "pong"
    assert "groq call failed (RuntimeError: rate limit reached); using gemini" in caplog.text


def test_run_config_tags_module_version_and_topic():
    config = run_config("research", topic="EV two-wheelers", thread_id="t-1", cfg=make_settings(run_version="v2"))

    assert config["tags"] == ["research", "v2"]
    assert config["metadata"] == {"module": "research", "version": "v2", "topic": "EV two-wheelers"}
    assert config["configurable"] == {"thread_id": "t-1"}


def test_extra_metadata_cannot_overwrite_version():
    config = run_config("chatbot", cfg=make_settings(run_version="v2"), version="v1", user="u1")

    assert config["metadata"] == {"user": "u1", "module": "chatbot", "version": "v2"}



def test_gpt_oss_on_groq_thinks_less_by_default_and_other_models_are_untouched():
    low = get_chat_model("groq", cfg=make_settings(**{**GROQ, "groq_model": "openai/gpt-oss-20b"}))
    assert low.reasoning_effort == "low"
    off = get_chat_model("groq", cfg=make_settings(**{**GROQ, "groq_model": "openai/gpt-oss-20b"},
                                                   groq_reasoning_effort=""))  # fmt: skip
    assert off.reasoning_effort is None
    other = get_chat_model("groq", cfg=make_settings(**{**GROQ, "groq_model": "llama-3.1-8b-instant"}))
    assert other.reasoning_effort is None


def test_with_a_spare_the_primary_retries_once_then_hands_over():
    from app.llm.provider import SPARE_RETRIES

    llm = get_llm(cfg=make_settings(**GROQ, **GEMINI))
    assert llm.runnable.bound.max_retries == SPARE_RETRIES  # the primary, behind the fallback wrapper
    assert get_llm(cfg=make_settings(**GROQ)).max_retries == 3  # alone: the full retries


def test_model_specs_are_parsed_and_checked():
    from app.llm.provider import parse_model_spec

    assert parse_model_spec("groq/openai/gpt-oss-20b", "CHAT_LLM") == ("groq", "openai/gpt-oss-20b")
    with pytest.raises(ValueError, match="CHAT_LLM"):
        parse_model_spec("openai-only", "CHAT_LLM")


def test_llm_spare_off_means_no_switch_to_the_other_provider():
    # PR #30 review: the evaluation turns the spare off so one model answers every call
    from app.llm.provider import _primary_and_fallback, spare_provider

    both = {"groq_api_key": "g", "groq_model": "m", "gemini_api_key": "k", "gemini_model": "n", "llm_provider": "groq"}
    assert spare_provider("groq", make_settings(**both)) == "gemini"  # the default: as before
    off = make_settings(**both, llm_spare=False)
    assert spare_provider("groq", off) is None
    assert _primary_and_fallback(off) == ("groq", None)
