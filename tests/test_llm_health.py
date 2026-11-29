"""Faster failover: a failing AI model is remembered and skipped while the spare provider answers (app.llm.health).

All offline: fake chat models and a fake clock, no keys and no network.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableWithFallbacks

from app.config import Settings
from app.llm import health as health_module
from app.llm.health import HEALTH, ProviderHealth, is_daily_quota, is_provider_error
from app.llm.provider import (
    SPARE_RETRIES,
    SPARE_TIMEOUT_SECONDS,
    TIMEOUT_SECONDS,
    get_llm,
    model_key,
    model_key_for,
    with_fallback,
)

GROQ = {"groq_api_key": "gk", "groq_model": "llama-3.1-8b-instant"}
GEMINI = {"gemini_api_key": "gm", "gemini_model": "gemini-2.0-flash"}


class ServiceUnavailableError(Exception):
    """Named like the SDKs' 503 errors."""


class RateLimitError(Exception):
    """Named like the SDKs' 429 errors."""


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Model(BaseChatModel):
    """Answers `reply`, or raises `failure` on every call; counts calls."""

    reply: str = "ok"
    failure: Any = None
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> ChatResult:
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        return ChatResult(generations=[ChatGeneration(message=AIMessage(self.reply))])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(HEALTH, "_clock", fake)
    return fake


def make_settings(**values: Any) -> Settings:
    """Settings with nothing from the real .env (the same helper as tests/test_llm_provider.py)."""
    base = {"llm_provider": "groq", "groq_api_key": "", "groq_model": "", "gemini_api_key": "", "gemini_model": ""}
    return Settings(_env_file=None, **{**base, **values})


# ---- the failure record ----


def test_provider_errors_are_told_apart_from_our_own_mistakes() -> None:
    assert is_provider_error(ServiceUnavailableError("503"))
    assert is_provider_error(TimeoutError()) and is_provider_error(ConnectionError())
    assert not is_provider_error(ValueError("bad JSON")) and not is_provider_error(KeyError("x"))
    assert is_daily_quota(ServiceUnavailableError("Quota exceeded: requests per day"))
    assert not is_daily_quota(ServiceUnavailableError("Quota exceeded: requests per minute"))
    assert not is_daily_quota(ValueError("per day"))  # not a provider error at all


def test_one_failure_is_not_enough_two_within_a_minute_trip_the_model() -> None:
    clock = FakeClock()
    health = ProviderHealth(clock)
    health.record_failure("groq/m", TimeoutError())
    assert not health.is_down("groq/m")
    clock.now += 10
    health.record_failure("groq/m", TimeoutError())
    assert health.is_down("groq/m") and not health.is_down("gemini/m")


def test_failures_far_apart_do_not_add_up() -> None:
    clock = FakeClock()
    health = ProviderHealth(clock)
    health.record_failure("k", TimeoutError())
    clock.now += health_module.WINDOW_SECONDS + 1
    health.record_failure("k", TimeoutError())
    assert not health.is_down("k")


def test_a_tripped_model_is_tried_again_after_the_cooldown() -> None:
    clock = FakeClock()
    health = ProviderHealth(clock)
    health.record_failure("k", RateLimitError("429"))
    health.record_failure("k", RateLimitError("429"))
    clock.now += health_module.COOLDOWN_SECONDS - 1
    assert health.is_down("k")
    clock.now += 2
    assert not health.is_down("k")


def test_after_timeouts_or_server_errors_the_pause_is_longer() -> None:
    clock = FakeClock()
    health = ProviderHealth(clock)
    health.record_failure("k", TimeoutError())
    health.record_failure("k", ServiceUnavailableError("504 DEADLINE_EXCEEDED"))
    clock.now += health_module.COOLDOWN_SECONDS + 1
    assert health.is_down("k"), "an overloaded service is not asked again after only a minute"
    clock.now = 1000.0 + health_module.HANG_COOLDOWN_SECONDS + 1
    assert not health.is_down("k")


def test_hangs_and_rate_limits_are_told_apart() -> None:
    from app.llm.health import is_hang

    assert is_hang(TimeoutError()) and is_hang(ServiceUnavailableError("503"))
    assert is_hang(RuntimeError("504 DEADLINE_EXCEEDED. Deadline expired"))
    assert not is_hang(RateLimitError("429 Too Many Requests")) and not is_hang(ConnectionError())


def test_a_used_up_daily_quota_trips_at_once_for_longer() -> None:
    clock = FakeClock()
    health = ProviderHealth(clock)
    health.record_failure("k", ServiceUnavailableError("429 RESOURCE_EXHAUSTED: GenerateRequestsPerDay"))
    clock.now += health_module.COOLDOWN_SECONDS + 1
    assert health.is_down("k")
    clock.now = 1000.0 + health_module.QUOTA_COOLDOWN_SECONDS + 1
    assert not health.is_down("k")


def test_bad_replies_and_successes_never_trip_a_model() -> None:
    health = ProviderHealth(FakeClock())
    for _ in range(5):
        health.record_failure("k", ValueError("the reply was not JSON"))
    assert not health.is_down("k")
    health.record_failure("k", TimeoutError())
    health.record_success("k")
    health.record_failure("k", TimeoutError())
    assert not health.is_down("k"), "a success in between clears the count"


# ---- the fallback wrapper ----


def test_a_healthy_primary_is_used_every_time_and_the_spare_never(clock: FakeClock) -> None:
    primary, spare = Model(reply="primary"), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m")
    assert [llm.invoke("hi").text for _ in range(5)] == ["primary"] * 5
    assert primary.calls == 5 and spare.calls == 0


def test_a_failing_primary_is_skipped_after_two_failures(clock: FakeClock) -> None:
    primary, spare = Model(failure=ServiceUnavailableError("503")), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m")
    assert [llm.invoke("hi").text for _ in range(4)] == ["spare"] * 4
    assert primary.calls == 2, "after two failures the primary is not called (and not waited on) any more"
    assert spare.calls == 4


def test_the_primary_is_tried_again_after_the_cooldown_and_kept_when_it_works(clock: FakeClock) -> None:
    primary, spare = Model(failure=ServiceUnavailableError("503")), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m")
    llm.invoke("hi")
    llm.invoke("hi")
    primary.failure = None
    primary.reply = "primary again"
    assert llm.invoke("hi").text == "spare"
    clock.now += health_module.HANG_COOLDOWN_SECONDS + 1  # 503s: the longer pause
    assert llm.invoke("hi").text == "primary again"
    assert llm.invoke("hi").text == "primary again"


def test_a_primary_that_returns_bad_output_is_never_skipped(clock: FakeClock) -> None:
    primary, spare = Model(failure=ValueError("not JSON")), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m")
    for _ in range(4):
        assert llm.invoke("hi").text == "spare"
    assert primary.calls == 4


def test_models_are_remembered_separately(clock: FakeClock) -> None:
    down = with_fallback(Model(failure=TimeoutError()), Model(reply="spare"), "groq", "gemini", health_key="groq/a")
    down.invoke("hi")
    down.invoke("hi")
    other_primary = Model(reply="b works")
    other = with_fallback(other_primary, Model(reply="spare"), "groq", "gemini", health_key="groq/b")
    assert other.invoke("hi").text == "b works"


def test_async_calls_skip_a_failing_primary_too(clock: FakeClock) -> None:
    primary, spare = Model(failure=TimeoutError()), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m")

    async def three_calls() -> list[str]:
        return [(await llm.ainvoke("hi")).text for _ in range(3)]

    assert asyncio.run(three_calls()) == ["spare"] * 3
    assert primary.calls == 2


# ---- what the provider layer builds ----


def test_with_a_spare_the_primary_waits_less_and_does_not_retry() -> None:
    llm = get_llm(cfg=make_settings(**GROQ, **GEMINI))
    assert isinstance(llm, RunnableWithFallbacks)
    primary, spare = llm.runnable.bound, llm.fallbacks[0]
    assert primary.max_retries == SPARE_RETRIES == 0
    assert primary.request_timeout == SPARE_TIMEOUT_SECONDS == 20
    assert spare.timeout == TIMEOUT_SECONDS, "the spare keeps the full timeout: it is the last chance"
    assert llm.health_key == "groq/llama-3.1-8b-instant"


def test_alone_a_provider_keeps_its_full_retries_and_timeout() -> None:
    llm = get_llm(cfg=make_settings(**GROQ))
    assert llm.max_retries == 3 and llm.request_timeout == TIMEOUT_SECONDS


def test_model_keys_match_between_the_settings_and_the_model_objects() -> None:
    cfg = make_settings(**GROQ, **GEMINI)
    llm = get_llm(cfg=cfg)
    assert model_key(llm.runnable.bound) == model_key_for("groq", cfg) == "groq/llama-3.1-8b-instant"
    assert model_key(llm.fallbacks[0]) == model_key_for("gemini", cfg) == "gemini/gemini-2.0-flash"
