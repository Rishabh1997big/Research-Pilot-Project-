"""The chatbot's LLM: the team's ONE provider layer (app/llm/provider.py: Groq or Gemini, chosen in .env).

Before the combined project the ragbot had its own switch (anthropic / openai / google). That is gone: there is a single
place to configure models now, and the research agent and the chatbot always use the same provider.

`get_llm()` returns a plain chat model (the engine binds tools to it), with the provider's own timeout and retries.
`get_fallback_llm()` returns the other provider's model when both are configured; the chat engine puts it behind the
primary one itself, binding tools to each separately (a fallback wrapper cannot bind tools afterwards).
Tests never call these: they inject fake models.
"""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel

from app.llm.provider import PROVIDERS, get_chat_model, is_configured
from app.llm.provider import settings as team_settings

CHAT_RETRIES_WITH_SPARE = 0  # a rate limit says "wait 15 s"; the SDK sleeps that long per retry, so hand over at once


def get_llm() -> BaseChatModel:
    """The primary provider's chat model from the team settings (LLM_PROVIDER, GROQ_*/GEMINI_* in .env).
    With a spare provider configured it does not retry (any failure moves straight to the spare); alone it keeps the
    full retries."""
    provider = _active_provider()
    if not is_configured(provider):
        # Same message style as the provider layer: say exactly which .env values are missing.
        prefix = provider.upper()
        raise ValueError(f"LLM_PROVIDER is {provider}, but {prefix}_API_KEY or {prefix}_MODEL is empty in .env")
    retries = CHAT_RETRIES_WITH_SPARE if get_fallback_llm() is not None else None
    return get_chat_model(provider, temperature=0.0, max_retries=retries)


def get_fallback_llm() -> BaseChatModel | None:
    """The other provider's chat model when both providers are configured in .env, else None. Never raises: a broken
    fallback must not stop the chat from starting."""
    try:
        primary = _active_provider()
        other = next(p for p in PROVIDERS if p != primary)
        return get_chat_model(other, temperature=0.0) if is_configured(other) else None
    except Exception:
        return None


def _active_provider() -> str:
    """LLM_PROVIDER when configured, else the other provider when only that one is (app.llm.provider.active_provider,
    through this module's is_configured)."""
    chosen = team_settings.llm_provider
    if is_configured(chosen):
        return chosen
    other = next(p for p in PROVIDERS if p != chosen)
    return other if is_configured(other) else chosen
