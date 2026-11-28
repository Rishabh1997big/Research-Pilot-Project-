"""RA2: LLM access for the research agent: one dependable call on top of the provider layer (app.llm.provider, T02).

    from app.agents.research.llm import structured_call

    plan = structured_call("planner", PlanResult, messages, config=config)   # a validated PlanResult

Roles: default, planner, writer, verifier, cheap (query generation, triage, change classification). A role uses the
model named in RA_LLM_<ROLE> ("provider/model", e.g. "groq/openai/gpt-oss-20b"); an unset role uses the default
model of app.llm, which already has the other provider as fallback and its own retries for rate limits and timeouts.

structured_call():
1. asks for structured output; if the model cannot do that, or its answer does not parse,
2. calls the plain model and takes the JSON out of its reply (code fences and text around it are ignored),
3. on an invalid reply asks again (up to `retries` times) with "Your last reply was invalid: <why>",
4. raises LLMOutputError when the last reply is still invalid, and LLMUnavailable when the provider is down (the
   provider's own message is logged, never shown).
Every call first waits for the rate throttle (RA_LLM_RPM, 0 = off) and counts against the run's max_llm_calls.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ValidationError

from app.agents.research.budgets import SYSTEM_CLOCK, Clock, RunBudget
from app.agents.research.config import ResearchConfig
from app.agents.research.errors import LLMOutputError, LLMUnavailable
from app.config import settings
from app.llm import provider
from app.llm.usage import UsageCounter

logger = logging.getLogger(__name__)

ROLES = ("default", "planner", "writer", "verifier", "cheap")
MAX_THROTTLE_WAIT_S = 60
PARSE_ERRORS = (OutputParserException, ValidationError, ValueError, KeyError, TypeError)
FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)

M = TypeVar("M", bound=BaseModel)
LLMFactory = Callable[[str], Runnable]
UsageTracker = UsageCounter  # thread-safe totals of llm_calls, input_tokens, output_tokens (RA17 copies them)


def role_spec(role: str, config: ResearchConfig | None) -> tuple[str, str] | None:
    """(provider, model) configured for a role, or None when the role uses app.llm's default model."""
    if role not in ROLES:
        raise ValueError(f"Unknown LLM role {role!r}; roles are {', '.join(ROLES)}")
    spec = ""
    if config is not None:
        spec = getattr(config, f"llm_{role}").strip() or config.llm_default.strip()
    if not spec:
        return None
    return provider.parse_model_spec(spec, f"RA_LLM_{role.upper()}")


def get_llm(role: str = "default", config: ResearchConfig | None = None) -> Runnable:
    """The chat model for a role. Unset roles (and unset default) use app.llm's default model (which has the other
    provider as spare); a role's own model gets the other provider's default model as spare too."""
    spec = role_spec(role, config)
    if spec is None:
        return provider.get_llm()
    name, model = spec
    spare = provider.spare_provider(name, settings)
    if spare is None:
        return provider.get_chat_model(name, cfg=provider.with_model(name, model, settings))
    role_cfg = provider.with_model(name, model, settings)
    primary = provider.get_chat_model(name, cfg=role_cfg, max_retries=provider.SPARE_RETRIES)
    return provider.with_fallback(primary, provider.get_chat_model(spare, cfg=settings), name, spare)


def get_structured_llm(role: str, schema: type[BaseModel], config: ResearchConfig | None = None) -> Runnable:
    """The role's model returning `schema` objects, using the structured output method that suits the provider, with
    the other provider (its default model) as spare when it is configured."""
    spec = role_spec(role, config)
    if spec is None:
        return provider.get_structured_llm(schema)
    name, model = spec
    spare = provider.spare_provider(name, settings)
    if spare is None:
        chat = provider.get_chat_model(name, cfg=provider.with_model(name, model, settings))
        return provider.structured_output(chat, name, schema)
    role_cfg = provider.with_model(name, model, settings)
    chat = provider.get_chat_model(name, cfg=role_cfg, max_retries=provider.SPARE_RETRIES)
    backup = provider.structured_output(provider.get_chat_model(spare, cfg=settings), spare, schema)
    return provider.with_fallback(provider.structured_output(chat, name, schema), backup, name, spare)


class Throttle:
    """Spaces calls to at most `rpm` per minute across the whole process (0 = no limit)."""

    def __init__(self, rpm: int, clock: Clock | None = None, max_wait: float = MAX_THROTTLE_WAIT_S) -> None:
        self.rpm = rpm
        self.clock = clock or SYSTEM_CLOCK
        self.max_wait = max_wait
        self._next_at = 0.0
        self._lock = threading.Lock()

    def acquire(self) -> None:
        if self.rpm <= 0:
            return
        interval = 60.0 / self.rpm
        with self._lock:
            now = self.clock.monotonic()
            wait = max(self._next_at - now, 0.0)
            if wait > self.max_wait:
                raise LLMUnavailable(message="The language model is rate limited right now. Please try again later.")
            self._next_at = max(self._next_at, now) + interval
        self.clock.sleep(wait)


_throttles: dict[int, Throttle] = {}
_throttles_lock = threading.Lock()


def shared_throttle(rpm: int) -> Throttle:
    with _throttles_lock:
        if rpm not in _throttles:
            _throttles[rpm] = Throttle(rpm)
        return _throttles[rpm]


class LLMAccess:
    """What the nodes use: models per role (injectable for tests), the throttle and the call counting."""

    def __init__(
        self,
        config: ResearchConfig,
        factory: LLMFactory | None = None,
        throttle: Throttle | None = None,
    ) -> None:
        self.config = config
        self._custom_factory = factory is not None
        self.factory = factory or (lambda role: get_llm(role, config))
        self.throttle = throttle or shared_throttle(config.llm_rpm)
        self._models: dict[str, Runnable] = {}
        self._lock = threading.Lock()

    def model(self, role: str) -> Runnable:
        with self._lock:
            if role not in self._models:
                self._models[role] = self.factory(role)
            return self._models[role]

    def structured_model(self, role: str, schema: type[BaseModel]) -> Runnable | None:
        """The role's model with structured output, or None when the model cannot do structured output."""
        try:
            if self._custom_factory:
                return self.model(role).with_structured_output(schema)
            return get_structured_llm(role, schema, self.config)
        except (NotImplementedError, AttributeError):
            return None

    def structured_call(
        self,
        role: str,
        schema: type[M],
        messages: Sequence[BaseMessage],
        *,
        retries: int = 2,
        budget: RunBudget | None = None,
        usage: UsageTracker | None = None,
    ) -> M:
        llm = self.model(role)
        run_config: dict[str, Any] = {"callbacks": [usage]} if usage is not None else {}
        history = list(messages)
        attempts_left = retries + 1

        def before_call() -> None:
            if budget is not None:
                budget.spend("llm_calls")
            self.throttle.acquire()

        # 1. structured output
        structured = self.structured_model(role, schema)
        if structured is not None:
            before_call()
            try:
                return _as_model(schema, structured.invoke(history, config=run_config))
            except PARSE_ERRORS as exc:
                attempts_left -= 1
                history += _retry_note(exc)
            except NotImplementedError:
                pass
            except Exception as exc:
                if is_provider_error(exc):
                    # the SDK already retried: asking again through the plain path only multiplied the waits
                    logger.warning("LLM %s call failed: %s", role, type(exc).__name__)
                    raise LLMUnavailable() from exc
                # e.g. the provider rejected the schema; the plain call decides
                logger.warning("Structured %s call failed (%s); trying plain JSON", role, type(exc).__name__)

        # 2. plain model, JSON taken from the reply
        last_error: Exception | None = None
        while attempts_left > 0:
            attempts_left -= 1
            before_call()
            try:
                reply = llm.invoke(history, config=run_config)
            except Exception as exc:
                logger.warning("LLM %s call failed: %s", role, type(exc).__name__)
                raise LLMUnavailable() from exc
            text = getattr(reply, "text", None)
            text = text if isinstance(text, str) else str(getattr(reply, "content", reply))
            try:
                return schema.model_validate(extract_json(text))
            except PARSE_ERRORS as exc:
                last_error = exc
                history += [reply, *_retry_note(exc)] if isinstance(reply, BaseMessage) else _retry_note(exc)
        raise LLMOutputError(message="The language model did not return a usable answer.") from last_error


def structured_call(
    role: str,
    schema: type[M],
    messages: Sequence[BaseMessage],
    *,
    config: ResearchConfig,
    retries: int = 2,
    access: LLMAccess | None = None,
    budget: RunBudget | None = None,
    usage: UsageTracker | None = None,
) -> M:
    return (access or LLMAccess(config)).structured_call(
        role, schema, messages, retries=retries, budget=budget, usage=usage
    )


def extract_json(text: str) -> Any:
    """The first JSON object in a model reply: each ``` fenced block in turn, then the whole text; in each, the first
    "{" where a complete object starts (text before or after it, even with braces, is ignored)."""
    decoder = json.JSONDecoder()
    for body in [*FENCE.findall(text), text]:
        start = body.find("{")
        while start >= 0:
            try:
                value, _ = decoder.raw_decode(body, start)
            except json.JSONDecodeError:
                start = body.find("{", start + 1)
                continue
            if isinstance(value, dict):
                return value
            start = body.find("{", start + 1)
    raise ValueError("The reply contains no JSON object")


PROVIDER_ERROR_NAMES = ("ratelimit", "timeout", "connection", "unavailable", "internalserver", "servererror",
                        "resourceexhausted", "apistatus", "overloaded", "deadlineexceeded")  # fmt: skip


def is_provider_error(exc: BaseException) -> bool:
    """A rate limit, timeout, connection or server error (not a problem with our request or the reply)."""
    for err in (exc, exc.__cause__):
        if err is None:
            continue
        name = type(err).__name__.lower()
        if any(part in name for part in PROVIDER_ERROR_NAMES):
            return True
        status = getattr(err, "status_code", None) or getattr(err, "code", None)
        if isinstance(status, int) and (status == 429 or status >= 500):
            return True
        if isinstance(err, (ConnectionError, TimeoutError)):
            return True
    return False


def _as_model(schema: type[M], value: Any) -> M:
    if isinstance(value, schema):
        return value
    if isinstance(value, BaseModel):
        value = value.model_dump()
    return schema.model_validate(value)


def _retry_note(exc: Exception) -> list[BaseMessage]:
    # a HumanMessage: Gemini's LangChain adapter drops a SystemMessage that is not the first message, so the model
    # never saw the note and every retry repeated the first attempt
    return [HumanMessage(f"Your last reply was invalid: {_summary(exc)}. Reply with valid JSON only.")]


def _summary(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()[:3]]
        return "; ".join(parts)
    if isinstance(exc, OutputParserException):
        cause = exc.__cause__
        return _summary(cause) if isinstance(cause, Exception) and cause is not exc else "not valid JSON"
    if isinstance(exc, json.JSONDecodeError):
        return "not valid JSON"
    return str(exc)[:200] or type(exc).__name__
