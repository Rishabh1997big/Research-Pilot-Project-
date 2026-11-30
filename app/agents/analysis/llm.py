"""D1 (A0): the analysis agent's one way to call the AI, over the team layer (app.llm.provider.get_llm).

    from app.agents.analysis.llm import structured_call

    result = structured_call(prompt, SectionSentiment)   # a validated SectionSentiment

Same pattern as the research agent's structured_call (app/agents/research/llm.py), kept small:
1. temperature 0, the system prompt from prompts.py, then `prompt`;
2. the JSON object is taken from the reply (code fences and text around it are ignored) and validated with `schema`;
3. an invalid reply is retried once with "Your last reply was invalid: <why>";
4. still invalid -> LLMOutputError; provider down or rate limited -> LLMUnavailable. Both carry a public code and
   message (E_LLM_UNAVAILABLE) and never the provider's own text. Callers fail soft: they catch these and add a warning.
"""

from __future__ import annotations

import logging
from typing import TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ValidationError

from app.agents.analysis.prompts import RETRY_PROMPT, SYSTEM_PROMPT
from app.agents.research.errors import LLMOutputError, LLMUnavailable
from app.agents.research.llm import extract_json
from app.llm import provider

logger = logging.getLogger(__name__)

RETRIES = 1
PARSE_ERRORS = (ValidationError, ValueError, KeyError, TypeError)

M = TypeVar("M", bound=BaseModel)

__all__ = ["LLMOutputError", "LLMUnavailable", "model_name", "structured_call"]


def structured_call(prompt: str, schema: type[M], *, llm: Runnable | None = None, retries: int = RETRIES) -> M:
    """Ask the model with `prompt` and return its reply as a validated `schema` object.

    `llm` is for tests (a fake model); by default the team layer's model at temperature 0 is used.
    """
    model = llm if llm is not None else provider.get_llm(temperature=0.0)
    history: list[BaseMessage] = [SystemMessage(SYSTEM_PROMPT), HumanMessage(prompt)]
    last_error: Exception | None = None
    for _ in range(retries + 1):
        try:
            reply = model.invoke(history)
        except Exception as exc:
            logger.warning("Analysis LLM call failed: %s", type(exc).__name__)
            raise LLMUnavailable() from exc
        text = getattr(reply, "text", None)
        text = text if isinstance(text, str) else str(getattr(reply, "content", reply))
        try:
            return schema.model_validate(extract_json(text))
        except PARSE_ERRORS as exc:
            last_error = exc
            note = HumanMessage(RETRY_PROMPT.format(problem=_summary(exc)))
            history += [reply, note] if isinstance(reply, BaseMessage) else [note]
    raise LLMOutputError(message="The language model did not return a usable answer.") from last_error


def model_name(llm: Runnable | None = None) -> str:
    """Analysis.model as "provider/model": of `llm` when given, else the team layer's primary model."""
    try:
        if isinstance(llm, BaseChatModel):
            return provider.model_key(llm)
        primary = provider.active_provider()
        return provider.model_key_for(primary)
    except Exception:  # an unconfigured provider must not break an analysis; the name is only a label
        return "unknown"


def _summary(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()[:3]]
        return "; ".join(parts)
    return str(exc)[:200] or type(exc).__name__
