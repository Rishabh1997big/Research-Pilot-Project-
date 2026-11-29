"""A4: AI calls stay under each provider's per-minute limits (app.llm.pacing), and A2: retries wait the seconds the
provider asked for (app.llm.health.suggested_wait). Offline: fake models, a fake clock, no keys, no network."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.config import Settings
from app.llm import pacing as pacing_module
from app.llm.health import HEALTH, suggested_wait
from app.llm.pacing import OUTPUT_TOKENS_GUESS, PACER, Pacer, estimate_tokens, limits_from_settings
from app.llm.provider import with_fallback


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(round(seconds, 3))
        self.now += seconds


class Model(BaseChatModel):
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


def pacer(limits: dict[str, tuple[int, int]], time: FakeTime) -> Pacer:
    return Pacer(limits=lambda key: limits.get(key, (0, 0)), clock=time.clock, sleep=time.sleep)


@pytest.fixture
def paced(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    """The process-wide PACER with a fake clock and limits for "groq/m" (2 calls a minute) only."""
    time = FakeTime()
    monkeypatch.setattr(PACER, "_limits", lambda key: {"groq/m": (2, 0), "gemini/m": (2, 0)}.get(key, (0, 0)))
    monkeypatch.setattr(PACER, "_clock", time.clock)
    monkeypatch.setattr(PACER, "_sleep", time.sleep)
    monkeypatch.setattr(HEALTH, "_clock", time.clock)
    return time


# ---- the pacer ----


def test_requests_per_minute_are_counted_and_freed_after_a_minute() -> None:
    time = FakeTime()
    p = pacer({"k": (2, 0)}, time)
    assert p.try_take("k", 10) and p.try_take("k", 10)
    assert not p.try_take("k", 10), "a third call within the minute does not fit"
    time.now += 30
    assert not p.try_take("k", 10)
    time.now += 31
    assert p.try_take("k", 10)


def test_tokens_per_minute_are_counted() -> None:
    time = FakeTime()
    p = pacer({"k": (0, 1000)}, time)
    assert p.try_take("k", 600)
    assert not p.try_take("k", 600), "1,200 tokens would pass the 1,000 limit"
    assert p.try_take("k", 300)


def test_a_call_bigger_than_the_whole_limit_is_not_held_back() -> None:
    p = pacer({"k": (0, 1000)}, FakeTime())
    assert p.try_take("k", 5000)


def test_take_waits_for_room_and_never_longer_than_the_maximum() -> None:
    time = FakeTime()
    p = pacer({"k": (1, 0)}, time)
    assert p.take("k", 10) == 0
    time.now += 50
    waited = p.take("k", 10)
    assert waited == pytest.approx(10.0) and time.slept == [10.0], "waited until the first call left the window"
    time.slept.clear()
    waited = p.take("k", 10, max_wait=5)
    assert waited == pytest.approx(5.0), "never more than max_wait: then the call is sent anyway"


def test_without_limits_nothing_is_counted_or_waited() -> None:
    time = FakeTime()
    p = pacer({}, time)
    for _ in range(100):
        assert p.try_take("k", 10_000)
    assert p.take("k", 10_000) == 0 and time.slept == []
    assert not p.active("k") and not p.active("")


def test_tokens_are_estimated_from_the_messages() -> None:
    assert estimate_tokens("x" * 400) == 100 + OUTPUT_TOKENS_GUESS
    assert estimate_tokens([HumanMessage("x" * 400), HumanMessage("y" * 400)]) >= 200 + OUTPUT_TOKENS_GUESS


def test_limits_come_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.config

    monkeypatch.setattr(app.config, "settings", Settings(_env_file=None, groq_rpm=30, groq_tpm=7000, gemini_rpm=0))
    assert limits_from_settings("groq/openai/gpt-oss-120b") == (30, 7000)
    assert limits_from_settings("gemini/gemini-3.1-flash-lite") == (0, 0)
    assert limits_from_settings("FakeChatModel/") == (0, 0)


def test_the_defaults_match_groqs_free_tier_and_leave_gemini_unpaced() -> None:
    defaults = Settings(_env_file=None)
    assert (defaults.groq_rpm, defaults.groq_tpm) == (30, 7000)
    assert (defaults.gemini_rpm, defaults.gemini_tpm) == (0, 0)


# ---- the fallback wrapper with pacing ----


def test_a_full_primary_sends_the_call_to_the_spare_at_once(paced: FakeTime) -> None:
    primary, spare = Model(reply="primary"), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m", fallback_key="")
    assert [llm.invoke("hi").text for _ in range(3)] == ["primary", "primary", "spare"]
    assert paced.slept == [], "no waiting: the spare answered the third call"
    paced.now += 61
    assert llm.invoke("hi").text == "primary", "a minute later the primary has room again"


def test_the_spare_waits_for_room_instead_of_hitting_its_limit(paced: FakeTime) -> None:
    primary, spare = Model(failure=TimeoutError()), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/other", fallback_key="gemini/m")
    assert [llm.invoke("hi").text for _ in range(2)] == ["spare", "spare"]
    assert paced.slept == []
    assert llm.invoke("hi").text == "spare"
    assert paced.slept and paced.slept[0] <= pacing_module.MAX_WAIT_SECONDS


def test_with_pacing_the_primary_is_still_used_while_it_has_room_and_errors_still_fail_over(paced: FakeTime) -> None:
    primary, spare = Model(failure=ValueError("bad")), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m", fallback_key="gemini/m")
    assert llm.invoke("hi").text == "spare" and primary.calls == 1


def test_with_pacing_both_failing_raises_the_primarys_error_like_before(paced: FakeTime) -> None:
    primary, spare = Model(failure=TimeoutError("primary down")), Model(failure=ConnectionError("spare down"))
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m", fallback_key="gemini/m")
    with pytest.raises(TimeoutError, match="primary down"):
        llm.invoke("hi")


def test_with_pacing_async_calls_are_paced_too(paced: FakeTime) -> None:
    primary, spare = Model(reply="primary"), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m", fallback_key="")

    async def three() -> list[str]:
        return [(await llm.ainvoke("hi")).text for _ in range(3)]

    assert asyncio.run(three()) == ["primary", "primary", "spare"]


def test_without_limits_the_wrapper_behaves_exactly_as_before() -> None:
    primary, spare = Model(reply="primary"), Model(reply="spare")
    llm = with_fallback(primary, spare, "groq", "gemini", health_key="groq/m", fallback_key="gemini/m")
    assert [llm.invoke("hi").text for _ in range(50)] == ["primary"] * 50 and spare.calls == 0


# ---- A2: the seconds the provider asked for ----


class RateLimitError(Exception):
    pass


def test_the_wait_a_provider_asks_for_is_read_from_its_message() -> None:
    groq = RateLimitError("Rate limit reached for model `openai/gpt-oss-120b` ... Please try again in 6.555s.")
    assert suggested_wait(groq, default=8) == pytest.approx(6.555)
    assert suggested_wait(RateLimitError("Please retry in 41.6s."), default=8) == 20.0, "kept to at most 20 s"
    assert suggested_wait(RateLimitError("try again in 585ms"), default=8) == 2.0, "and at least 2 s"
    assert suggested_wait(RateLimitError("try again in 1m2.5s"), default=8) == 20.0
    assert suggested_wait(RateLimitError("try again in 1m2.5s"), default=8, high=90) == pytest.approx(62.5)
    assert suggested_wait(RateLimitError("rate limited"), default=8) == 8, "nothing said: the default"


def test_the_wait_is_found_in_the_cause_and_in_a_retry_after_header() -> None:
    class Response:
        headers = {"retry-after": "7"}

    class APIError(Exception):
        response = Response()

    wrapped = RuntimeError("the language model is unavailable")
    wrapped.__cause__ = APIError("429")
    assert suggested_wait(wrapped, default=8) == 7.0
    inner = RuntimeError("outer")
    inner.__cause__ = RateLimitError("Please try again in 3s")
    assert suggested_wait(inner, default=8) == 3.0
