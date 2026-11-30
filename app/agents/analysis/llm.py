"""D1 (A0): the analysis agent's one way to call the AI, over the team layer (app.llm.provider.get_llm).

    from app.agents.analysis.llm import CallInfo, structured_call

    info = CallInfo()
    result = structured_call(prompt, SectionSentiment, info=info)   # a validated SectionSentiment
    info.model                                                       # "provider/model" that really answered

Same pattern as the research agent's structured_call (app/agents/research/llm.py), and the same helpers (JSON
extraction, parse errors, the retry note), imported, not copied:
1. temperature 0, the system prompt from prompts.py, then `prompt`;
2. before every call: the research agent's process-wide throttle (RA_LLM_RPM, 0 = off), and, when no spare provider
   stands behind the model (the spare wrapper paces itself), the team pacer's per-provider limits (GROQ_RPM/TPM,
   GEMINI_RPM/TPM; app.llm.pacing), so analysis and research share the same free-tier budget;
3. the JSON object is taken from the reply and validated with `schema`; an invalid reply is retried once;
4. failures raise one of two families, which callers catch to fail soft (a warning, never a crash):
   - LLMUnavailable: the provider is down or rate limited ("try again later"), or, as LLMNotConfigured, no AI model
     is set up (missing key);
   - LLMOutputError: the reply stayed invalid, or, as LLMRequestRejected, the provider refused the request itself
     (for example a section that is too long), which retrying later does not fix.
   Messages are fixed public texts; the provider's own error text is only logged by type, never shown.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.agents.analysis.prompts import SYSTEM_PROMPT
from app.agents.research.config import ResearchConfig
from app.agents.research.errors import LLMOutputError, LLMUnavailable
from app.agents.research.llm import PARSE_ERRORS, Throttle, extract_json, shared_throttle
from app.agents.research.llm import _retry_note as retry_note  # the same retry wording as the research agent
from app.llm import provider
from app.llm.health import is_provider_error
from app.llm.pacing import PACER, estimate_tokens

logger = logging.getLogger(__name__)

RETRIES = 1
E_LLM_NOT_CONFIGURED = "E_LLM_NOT_CONFIGURED"
E_LLM_REJECTED = "E_LLM_REJECTED"
E_LLM_CALL_LIMIT = "E_LLM_CALL_LIMIT"

M = TypeVar("M", bound=BaseModel)

__all__ = [
    "CallInfo",
    "LLMCallLimitReached",
    "LLMNotConfigured",
    "LLMOutputError",
    "LLMRequestRejected",
    "LLMUnavailable",
    "model_name",
    "structured_call",
]


class LLMNotConfigured(LLMUnavailable):
    """No AI model is set up on this server (for example a missing API key). Caught as LLMUnavailable."""

    code = E_LLM_NOT_CONFIGURED

    def __init__(self) -> None:
        super().__init__(message="The AI model is not set up on this server, so the analysis cannot run.")


class LLMRequestRejected(LLMOutputError):
    """The provider refused the request itself (too long, not allowed). Caught as LLMOutputError."""

    code = E_LLM_REJECTED

    def __init__(self) -> None:
        super().__init__(message="The AI model could not process this text (for example, it is too long).")


@dataclass
class CallInfo:
    """Shared by the calls of one analysis (thread-safe): the model that answered last ("provider/model", the spare
    one included), every model that answered, the number of AI calls sent, and an optional hard cap on them."""

    model: str = ""
    models: list[str] = field(default_factory=list)
    calls: int = 0
    max_calls: int | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def take_call(self) -> None:
        """Count one AI call; LLMCallLimitReached when the cap is used up (nothing is sent then)."""
        with self._lock:
            if self.max_calls is not None and self.calls >= self.max_calls:
                raise LLMCallLimitReached()
            self.calls += 1

    def answered(self, model: str) -> None:
        with self._lock:
            self.model = model
            if model and model not in self.models:
                self.models.append(model)


class LLMCallLimitReached(LLMUnavailable):
    """The analysis used up its cap on AI calls. Caught as LLMUnavailable (the step fails soft)."""

    code = E_LLM_CALL_LIMIT

    def __init__(self) -> None:
        super().__init__(message="The limit on AI calls for this analysis was reached.")


def structured_call(
    prompt: str,
    schema: type[M],
    *,
    llm: Runnable | None = None,
    retries: int = RETRIES,
    info: CallInfo | None = None,
    throttle: Throttle | None = None,
) -> M:
    """Ask the model with `prompt` and return its reply as a validated `schema` object.

    `llm` and `throttle` are for tests; by default the team layer's model at temperature 0 and the research agent's
    shared RA_LLM_RPM throttle are used."""
    model = llm if llm is not None else _default_model()
    throttle = throttle or _default_throttle()
    history: list[BaseMessage] = [SystemMessage(SYSTEM_PROMPT), HumanMessage(prompt)]
    last_error: Exception | None = None
    for _ in range(retries + 1):
        if info is not None:
            info.take_call()
        _wait_for_room(model, throttle, history)
        try:
            reply = model.invoke(history)
        except Exception as exc:
            logger.warning("Analysis LLM call failed: %s", type(exc).__name__)
            if is_provider_error(exc):
                raise LLMUnavailable() from exc
            raise LLMRequestRejected() from exc
        if info is not None:
            info.answered(answered_by(reply) or info.model or model_name(model))
        text = getattr(reply, "text", None)
        text = text if isinstance(text, str) else str(getattr(reply, "content", reply))
        try:
            return schema.model_validate(extract_json(text))
        except PARSE_ERRORS as exc:
            last_error = exc
            history += [reply, *retry_note(exc)] if isinstance(reply, BaseMessage) else retry_note(exc)
    raise LLMOutputError(message="The AI model did not return a usable answer.") from last_error


def answered_by(reply: Any) -> str:
    """ "provider/model" read from a reply's metadata ("" when the reply does not say)."""
    meta = getattr(reply, "response_metadata", None) or {}
    name = str(meta.get("model_name") or meta.get("model") or "").removeprefix("models/")
    if not name:
        return ""
    vendor = str(meta.get("model_provider") or ("gemini" if name.startswith("gemini") else ""))
    if vendor == "google_genai":
        vendor = "gemini"
    return f"{vendor}/{name}" if vendor else name


def model_name(llm: Runnable | None = None) -> str:
    """The configured model as "provider/model": of `llm` when given, else the team layer's primary model. Only a
    label for when no reply said which model answered; prefer CallInfo.model."""
    try:
        if isinstance(llm, BaseChatModel):
            return provider.model_key(llm)
        return provider.model_key_for(provider.active_provider())
    except Exception:  # an unconfigured provider must not break an analysis; the name is only a label
        return "unknown"


def _default_model() -> Runnable:
    try:
        return provider.get_llm(temperature=0.0)
    except Exception as exc:  # LLMConfigError (no key or model) and anything else while building the model
        logger.warning("Analysis LLM not available: %s", type(exc).__name__)
        raise LLMNotConfigured() from exc


def _default_throttle() -> Throttle:
    try:
        rpm = ResearchConfig.from_env().llm_rpm
    except ValueError:  # a broken RA_* setting must not stop the analysis; the provider limits still apply
        rpm = 0
    return shared_throttle(rpm)


def _wait_for_room(model: Runnable, throttle: Throttle, history: list[BaseMessage]) -> None:
    throttle.acquire()
    if isinstance(model, BaseChatModel):  # a bare model: nothing else paces it (a spare wrapper paces itself)
        PACER.take(provider.model_key(model), estimate_tokens(history))
