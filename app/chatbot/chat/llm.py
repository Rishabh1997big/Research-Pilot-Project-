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

from app.llm.provider import PROVIDERS, get_chat_model, is_configured, parse_model_spec, with_model
from app.llm.provider import settings as team_settings

CHAT_RETRIES_WITH_SPARE = 0  # a rate limit says "wait 15 s"; the SDK sleeps that long per retry, so hand over at once
CHAT_TIMEOUT_WITH_SPARE = 20  # seconds; a chat answer normally takes 1-5 s, so a longer wait means the service is stuck


def get_llm() -> BaseChatModel:
    """The chat model: CHAT_LLM ("provider/model") when set, else the primary provider's model from the team settings
    (LLM_PROVIDER, GROQ_*/GEMINI_* in .env). With a spare provider configured it does not retry (any failure moves
    straight to the spare) and waits at most CHAT_TIMEOUT_WITH_SPARE seconds; alone it keeps the full retries and
    timeout."""
    if _chat_spec():
        name, model = parse_model_spec(_chat_spec(), "CHAT_LLM")
        if not is_configured(name):
            raise ValueError(f"CHAT_LLM uses {name}, but {name.upper()}_API_KEY is empty in .env")
        cfg = with_model(name, model, team_settings)
        if get_fallback_llm() is None:
            return get_chat_model(name, temperature=0.0, cfg=cfg, max_retries=None)
        return get_chat_model(
            name, temperature=0.0, cfg=cfg, max_retries=CHAT_RETRIES_WITH_SPARE, timeout=CHAT_TIMEOUT_WITH_SPARE
        )
    provider = _active_provider()
    if not is_configured(provider):
        # Same message style as the provider layer: say exactly which .env values are missing.
        prefix = provider.upper()
        raise ValueError(f"LLM_PROVIDER is {provider}, but {prefix}_API_KEY or {prefix}_MODEL is empty in .env")
    if get_fallback_llm() is None:
        return get_chat_model(provider, temperature=0.0, max_retries=None)
    return get_chat_model(
        provider, temperature=0.0, max_retries=CHAT_RETRIES_WITH_SPARE, timeout=CHAT_TIMEOUT_WITH_SPARE
    )


def get_fallback_llm() -> BaseChatModel | None:
    """The other provider's chat model when both providers are configured in .env, else None. Never raises: a broken
    fallback must not stop the chat from starting. None with LLM_SPARE=false (no switching provider)."""
    try:
        if not getattr(team_settings, "llm_spare", True):
            return None
        if _chat_spec():
            primary, _ = parse_model_spec(_chat_spec(), "CHAT_LLM")
        else:
            primary = _active_provider()
        other = next(p for p in PROVIDERS if p != primary)
        return get_chat_model(other, temperature=0.0) if is_configured(other) else None
    except Exception:
        return None


def _chat_spec() -> str:
    """CHAT_LLM, or "" (also for older settings objects without the field: rule 3, new options only when set)."""
    return str(getattr(team_settings, "chat_llm", "") or "").strip()


def _active_provider() -> str:
    """LLM_PROVIDER when configured, else the other provider when only that one is (app.llm.provider.active_provider,
    through this module's is_configured)."""
    chosen = team_settings.llm_provider
    if is_configured(chosen):
        return chosen
    other = next(p for p in PROVIDERS if p != chosen)
    return other if is_configured(other) else chosen
