"""T02 (Rishabh): LLM provider layer.

Every agent gets its model from here, so switching providers is a .env change, not a code change:

    from app.llm.provider import get_llm, get_structured_llm

    get_llm().invoke("Hello").text                  # plain chat model
    get_structured_llm(Outline).invoke(messages)    # returns an Outline (Pydantic) object

Read replies with `.text`, not `.content`: Gemini returns `.content` as a list of blocks, `.text` is always a string.

LLM_PROVIDER picks the primary provider. If the other provider also has a key and a model in .env, it becomes the
fallback: each provider first retries on its own (rate limits, timeouts), and only if it still fails does the call
move to the other provider. A warning is logged when that happens, so a broken provider does not go unnoticed.
With only one provider configured there is no fallback.

To count LLM calls and tokens for RunMetrics, wrap the calls in `track_usage()` from app.llm.usage.
"""

import logging
from typing import Any, Literal

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.config import Settings, settings

logger = logging.getLogger(__name__)

Provider = Literal["groq", "gemini"]
PROVIDERS: tuple[Provider, ...] = ("groq", "gemini")

MAX_RETRIES = 3
SPARE_RETRIES = 1  # with a spare provider, retry once and then hand over (a used-up daily limit never recovers)
TIMEOUT_SECONDS = 60
REASONING_MODELS = ("openai/gpt-oss",)  # Groq models that accept reasoning_effort


class LLMConfigError(RuntimeError):
    """Raised when the provider that is needed has no API key or model in .env."""


def is_configured(provider: Provider, cfg: Settings = settings) -> bool:
    key, model = _key_and_model(provider, cfg)
    return bool(key and model)


def get_chat_model(
    provider: Provider, temperature: float = 0.0, cfg: Settings = settings, max_retries: int | None = None
) -> BaseChatModel:
    """One provider's chat model, with its own retry and timeout. No fallback.
    `max_retries` overrides MAX_RETRIES (the chat uses fewer when a spare provider can take over)."""
    retries = MAX_RETRIES if max_retries is None else max_retries
    key, model = _key_and_model(provider, cfg)
    if not key or not model:
        prefix = provider.upper()
        raise LLMConfigError(f"{prefix}_API_KEY and {prefix}_MODEL must both be set in .env to use {provider}")

    if provider == "groq":
        from langchain_groq import ChatGroq

        extra: dict[str, Any] = {}
        if cfg.groq_reasoning_effort and model.startswith(REASONING_MODELS):
            extra["reasoning_effort"] = cfg.groq_reasoning_effort
        return ChatGroq(
            model=model, api_key=key, temperature=temperature, max_retries=retries, timeout=TIMEOUT_SECONDS, **extra
        )

    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model, api_key=key, temperature=temperature, max_retries=retries, timeout=TIMEOUT_SECONDS
    )


def get_llm(temperature: float = 0.0, cfg: Settings = settings) -> Runnable:
    """The primary provider's model, with the other provider as fallback when it is configured."""
    primary, fallback = _primary_and_fallback(cfg)
    if fallback is None:
        return get_chat_model(primary, temperature, cfg)
    model = get_chat_model(primary, temperature, cfg, max_retries=SPARE_RETRIES)
    return with_fallback(model, get_chat_model(fallback, temperature, cfg), primary, fallback)


def get_structured_llm(schema: type[BaseModel], temperature: float = 0.0, cfg: Settings = settings) -> Runnable:
    """Like get_llm(), but every call returns an instance of `schema`.

    Structured output is attached to each provider before the fallback is added, because a fallback wrapper
    cannot add structured output afterwards.
    """
    primary, fallback = _primary_and_fallback(cfg)
    if fallback is None:
        return _structured(get_chat_model(primary, temperature, cfg), primary, schema)
    structured = _structured(get_chat_model(primary, temperature, cfg, max_retries=SPARE_RETRIES), primary, schema)
    return with_fallback(
        structured, _structured(get_chat_model(fallback, temperature, cfg), fallback, schema), primary, fallback
    )


def with_fallback(primary_runnable: Runnable, fallback_runnable: Runnable, primary: str, fallback: str) -> Runnable:
    """`primary_runnable` with `fallback_runnable` behind it, logging a warning whenever the fallback is needed."""
    notice = _FallbackNotice(primary, fallback)
    return primary_runnable.with_config(callbacks=[notice]).with_fallbacks([fallback_runnable])


class _FallbackNotice(BaseCallbackHandler):
    """Logs why the primary provider failed (after its own retries), just before the fallback takes over."""

    def __init__(self, primary: str, fallback: str) -> None:
        self.primary = primary
        self.fallback = fallback

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        reason = str(error).replace("\n", " ")[:200]
        logger.warning("%s call failed (%s: %s); using %s", self.primary, type(error).__name__, reason, self.fallback)


def structured_output(model: BaseChatModel, provider: Provider, schema: type[BaseModel]) -> Runnable:
    """`model` returning `schema` objects, with the structured output method that works best for its provider."""
    return _structured(model, provider, schema)


def _structured(model: BaseChatModel, provider: Provider, schema: type[BaseModel]) -> Runnable:
    if provider == "groq":
        # Constrained decoding, so the reply always matches the schema. LangChain's default (tool calling) failed on
        # every short prompt with gpt-oss models in testing: the model answered in prose instead of calling the tool.
        return model.with_structured_output(schema, method="json_schema", strict=True)
    return model.with_structured_output(schema)


def active_provider(cfg: Settings | None = None) -> Provider:
    """LLM_PROVIDER when its key and model are set; otherwise the other provider when that one is set (a setup with
    only GEMINI_API_KEY filled in works even if LLM_PROVIDER still says groq); otherwise LLM_PROVIDER (callers then
    report exactly which values are missing)."""
    cfg = cfg or settings
    chosen: Provider = cfg.llm_provider
    if is_configured(chosen, cfg):
        return chosen
    other = next(p for p in PROVIDERS if p != chosen)
    if is_configured(other, cfg):
        logger.warning("LLM_PROVIDER is %s but only %s is configured in .env; using %s", chosen, other, other)
        return other
    return chosen


def _primary_and_fallback(cfg: Settings) -> tuple[Provider, Provider | None]:
    primary: Provider = active_provider(cfg)
    if not is_configured(primary, cfg):
        raise LLMConfigError(
            f"LLM_PROVIDER is {primary}, but {primary.upper()}_API_KEY or {primary.upper()}_MODEL is empty in .env"
        )
    other = next(p for p in PROVIDERS if p != primary)
    return primary, (other if is_configured(other, cfg) else None)


def parse_model_spec(spec: str, setting: str) -> tuple[Provider, str]:
    """("groq", "openai/gpt-oss-20b") from "groq/openai/gpt-oss-20b"; ValueError naming `setting` when malformed."""
    name, _, model = spec.strip().partition("/")
    if name not in PROVIDERS or not model:
        raise ValueError(f"{setting} must look like 'groq/<model>' or 'gemini/<model>', not {spec!r}")
    return name, model  # type: ignore[return-value]


def with_model(provider: Provider, model: str, cfg: Settings = settings) -> Settings:
    """`cfg` with `provider`'s model replaced (the key stays)."""
    return cfg.model_copy(update={f"{provider}_model": model})


def spare_provider(provider: Provider, cfg: Settings = settings) -> Provider | None:
    """The other provider when it is configured (its own default model is the spare), else None."""
    other = next(p for p in PROVIDERS if p != provider)
    return other if is_configured(other, cfg) else None


def _key_and_model(provider: Provider, cfg: Settings) -> tuple[str, str]:
    if provider == "groq":
        return cfg.groq_api_key.strip(), cfg.groq_model.strip()
    return cfg.gemini_api_key.strip(), cfg.gemini_model.strip()
