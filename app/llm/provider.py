"""T02 (Rishabh): LLM provider layer.

Every agent gets its model from here, so switching providers is a .env change, not a code change:

    from app.llm.provider import get_llm, get_structured_llm

    get_llm().invoke("Hello").text                  # plain chat model
    get_structured_llm(Outline).invoke(messages)    # returns an Outline (Pydantic) object

Read replies with `.text`, not `.content`: Gemini returns `.content` as a list of blocks, `.text` is always a string.

LLM_PROVIDER picks the primary provider. If the other provider also has a key and a model in .env, it becomes the
fallback. With a fallback, the primary gets a shorter timeout and no retries of its own: any provider error moves the
call to the other provider at once, and app.llm.health remembers a failing model so later calls skip it for a while
instead of waiting on it again. A warning is logged when that happens, so a broken provider does not go unnoticed.
With only one provider configured there is no fallback, and the provider keeps its full retries and timeout.

To count LLM calls and tokens for RunMetrics, wrap the calls in `track_usage()` from app.llm.usage.
"""

import logging
from typing import Any, Literal

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.outputs import LLMResult
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.runnables.fallbacks import RunnableWithFallbacks
from pydantic import BaseModel

from app.config import Settings, settings
from app.llm.health import HEALTH
from app.llm.pacing import PACER, estimate_tokens

logger = logging.getLogger(__name__)

Provider = Literal["groq", "gemini"]
PROVIDERS: tuple[Provider, ...] = ("groq", "gemini")

MAX_RETRIES = 3
SPARE_RETRIES = 0  # with a spare provider, hand over at once: a retry waited the full timeout again (503/504, quotas)
TIMEOUT_SECONDS = 60
SPARE_TIMEOUT_SECONDS = 20  # the primary's timeout when a spare can answer (healthy calls take 3-10 s; hangs cost this)
REASONING_MODELS = ("openai/gpt-oss",)  # Groq models that accept reasoning_effort


class LLMConfigError(RuntimeError):
    """Raised when the provider that is needed has no API key or model in .env."""


def is_configured(provider: Provider, cfg: Settings = settings) -> bool:
    key, model = _key_and_model(provider, cfg)
    return bool(key and model)


def get_chat_model(
    provider: Provider,
    temperature: float = 0.0,
    cfg: Settings = settings,
    max_retries: int | None = None,
    timeout: float | None = None,
) -> BaseChatModel:
    """One provider's chat model, with its own retry and timeout. No fallback.
    `max_retries` and `timeout` override MAX_RETRIES and TIMEOUT_SECONDS (both are lower when a spare can take over)."""
    retries = MAX_RETRIES if max_retries is None else max_retries
    seconds = TIMEOUT_SECONDS if timeout is None else timeout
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
            model=model, api_key=key, temperature=temperature, max_retries=retries, timeout=seconds, **extra
        )

    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model=model, api_key=key, temperature=temperature, max_retries=retries, timeout=seconds
    )


def get_llm(temperature: float = 0.0, cfg: Settings = settings) -> Runnable:
    """The primary provider's model, with the other provider as fallback when it is configured."""
    primary, fallback = _primary_and_fallback(cfg)
    if fallback is None:
        return get_chat_model(primary, temperature, cfg)
    model = primary_with_spare(primary, temperature, cfg)
    return with_fallback(
        model, get_chat_model(fallback, temperature, cfg), primary, fallback,
        health_key=model_key_for(primary, cfg), fallback_key=model_key_for(fallback, cfg),
    )  # fmt: skip


def get_structured_llm(schema: type[BaseModel], temperature: float = 0.0, cfg: Settings = settings) -> Runnable:
    """Like get_llm(), but every call returns an instance of `schema`.

    Structured output is attached to each provider before the fallback is added, because a fallback wrapper
    cannot add structured output afterwards.
    """
    primary, fallback = _primary_and_fallback(cfg)
    if fallback is None:
        return _structured(get_chat_model(primary, temperature, cfg), primary, schema)
    structured = _structured(primary_with_spare(primary, temperature, cfg), primary, schema)
    backup = _structured(get_chat_model(fallback, temperature, cfg), fallback, schema)
    return with_fallback(
        structured, backup, primary, fallback,
        health_key=model_key_for(primary, cfg), fallback_key=model_key_for(fallback, cfg),
    )  # fmt: skip


def primary_with_spare(provider: Provider, temperature: float = 0.0, cfg: Settings = settings) -> BaseChatModel:
    """The model that a spare provider stands behind: no retries of its own and a shorter timeout."""
    return get_chat_model(provider, temperature, cfg, max_retries=SPARE_RETRIES, timeout=SPARE_TIMEOUT_SECONDS)


def with_fallback(
    primary_runnable: Runnable,
    fallback_runnable: Runnable,
    primary: str,
    fallback: str,
    health_key: str | None = None,
    notice: BaseCallbackHandler | None = None,
    fallback_key: str = "",
) -> Runnable:
    """`primary_runnable` with `fallback_runnable` behind it, logging a warning whenever the fallback is needed.

    The primary's errors and successes are recorded under `health_key` ("provider/model"; `primary` when not given),
    and while app.llm.health says that model is down, calls go straight to the fallback. `notice` replaces the
    default warning (the chat logs its own wording). With per-minute limits set for either model (app.llm.pacing;
    `fallback_key` names the spare's model), calls are paced to stay under them."""
    key = health_key or primary
    callbacks = [notice or _FallbackNotice(primary, fallback), _HealthRecorder(key)]
    return SkipFailingPrimary(
        runnable=primary_runnable.with_config(callbacks=callbacks),
        fallbacks=[fallback_runnable],
        health_key=key,
        fallback_key=fallback_key,
    )


class SkipFailingPrimary(RunnableWithFallbacks):
    """RunnableWithFallbacks that calls the fallback directly while the primary's model is marked down, and, when
    per-minute limits are set for either model, keeps the calls under them (app.llm.pacing)."""

    health_key: str = ""
    fallback_key: str = ""

    def invoke(self, input: Any, config: RunnableConfig | None = None, **kwargs: Any) -> Any:
        if not self.fallbacks:
            return super().invoke(input, config, **kwargs)
        if not self._paced():  # no limits set: exactly as before
            if HEALTH.is_down(self.health_key):
                return self.fallbacks[0].invoke(input, config, **kwargs)
            return super().invoke(input, config, **kwargs)
        tokens = estimate_tokens(input)
        first_error: Exception | None = None
        if not HEALTH.is_down(self.health_key) and PACER.try_take(self.health_key, tokens):
            try:
                return self.runnable.invoke(input, config, **kwargs)
            except self.exceptions_to_handle as exc:  # type: ignore[misc]
                first_error = exc
        PACER.take(self.fallback_key, tokens)
        try:
            return self.fallbacks[0].invoke(input, config, **kwargs)
        except self.exceptions_to_handle:  # type: ignore[misc]
            if first_error is not None:
                raise first_error from None  # like RunnableWithFallbacks: the primary's error when both failed
            raise

    async def ainvoke(self, input: Any, config: RunnableConfig | None = None, **kwargs: Any) -> Any:
        if not self.fallbacks:
            return await super().ainvoke(input, config, **kwargs)
        if not self._paced():
            if HEALTH.is_down(self.health_key):
                return await self.fallbacks[0].ainvoke(input, config, **kwargs)
            return await super().ainvoke(input, config, **kwargs)
        tokens = estimate_tokens(input)
        first_error: Exception | None = None
        if not HEALTH.is_down(self.health_key) and PACER.try_take(self.health_key, tokens):
            try:
                return await self.runnable.ainvoke(input, config, **kwargs)
            except self.exceptions_to_handle as exc:  # type: ignore[misc]
                first_error = exc
        await PACER.atake(self.fallback_key, tokens)
        try:
            return await self.fallbacks[0].ainvoke(input, config, **kwargs)
        except self.exceptions_to_handle:  # type: ignore[misc]
            if first_error is not None:
                raise first_error from None
            raise

    def _paced(self) -> bool:
        return PACER.active(self.health_key) or PACER.active(self.fallback_key)


class _HealthRecorder(BaseCallbackHandler):
    """Tells app.llm.health how each call to the primary model went."""

    def __init__(self, key: str) -> None:
        self.key = key

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        HEALTH.record_success(self.key)

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        HEALTH.record_failure(self.key, error)


def model_key_for(provider: Provider, cfg: Settings = settings) -> str:
    """"provider/model" for the provider's model in `cfg`: the key app.llm.health records failures under."""
    return f"{provider}/{_key_and_model(provider, cfg)[1]}"


def model_key(model: Any) -> str:
    """"provider/model" read from a chat model object (the chat engine only has the objects)."""
    kind = type(model).__name__
    name = "groq" if "groq" in kind.lower() else "gemini" if "google" in kind.lower() else kind
    model_name = str(getattr(model, "model_name", None) or getattr(model, "model", None) or "")
    return f"{name}/{model_name.removeprefix('models/')}"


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
    return primary, spare_provider(primary, cfg)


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
    """The other provider when it is configured (its own default model is the spare), else None. Also None with
    LLM_SPARE=false (settings.llm_spare): then a failing call fails instead of switching provider."""
    if not getattr(cfg, "llm_spare", True):  # older settings objects without the field: as before (rule 3)
        return None
    other = next(p for p in PROVIDERS if p != provider)
    return other if is_configured(other, cfg) else None


def _key_and_model(provider: Provider, cfg: Settings) -> tuple[str, str]:
    if provider == "groq":
        return cfg.groq_api_key.strip(), cfg.groq_model.strip()
    return cfg.gemini_api_key.strip(), cfg.gemini_model.strip()
