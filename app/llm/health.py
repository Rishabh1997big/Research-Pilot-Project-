"""Remembers which AI model is failing, so calls stop waiting on it while a spare provider can answer.

Without this, every call (every report section, every chat answer) waited for the broken model's full timeout before
the spare took over. Now:

- after FAILURES_TO_TRIP provider errors within WINDOW_SECONDS, the model is skipped for COOLDOWN_SECONDS (for
  HANG_COOLDOWN_SECONDS when the last error was a timeout or a server error: overload clears slowly);
- a used-up daily quota ("per day" in the error) is skipped at once for QUOTA_COOLDOWN_SECONDS (it cannot recover
  sooner);
- after the cooldown the model is simply tried again; a success clears its record.

Only provider errors count (rate limits, timeouts, connection and server errors), never a bad reply or our own
mistake. A model is only ever skipped when a spare provider is configured: app.llm.provider asks `is_down()` only
inside its fallback wrapper. Keys are "provider/model", because quotas are counted per model.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable

logger = logging.getLogger(__name__)

FAILURES_TO_TRIP = 2
WINDOW_SECONDS = 60.0
COOLDOWN_SECONDS = 60.0
QUOTA_COOLDOWN_SECONDS = 600.0
HANG_COOLDOWN_SECONDS = 120.0  # timeouts and 5xx (overload) clear slower than a per-minute limit (B, 29 Nov runs)

PROVIDER_ERROR_NAMES = ("ratelimit", "timeout", "connection", "unavailable", "internalserver", "servererror",
                        "resourceexhausted", "apistatus", "overloaded", "deadlineexceeded")  # fmt: skip
DAILY_QUOTA_HINTS = ("per day", "perday", "daily")
HANG_ERROR_NAMES = ("timeout", "deadlineexceeded", "unavailable", "internalserver", "servererror")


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


RETRY_HINT = re.compile(r"(?:try again|retry) in\s*(?:(\d+)m)?\s*(\d+(?:\.\d+)?)\s*(ms|s)\b", re.I)


def suggested_wait(exc: BaseException, default: float, low: float = 2.0, high: float = 20.0) -> float:
    """The seconds a provider asked us to wait in `exc` (its cause chain): a Retry-After header, or text such as
    "Please try again in 6.5s" (Groq) or "Please retry in 41.6s" (Gemini). Kept between `low` and `high`; `default`
    when the error says nothing."""
    err: BaseException | None = exc
    for _ in range(4):
        if err is None:
            break
        headers = getattr(getattr(err, "response", None), "headers", None)
        try:
            header = headers.get("retry-after") if headers is not None else None
            if header is not None:
                return min(max(float(header), low), high)
        except (TypeError, ValueError, AttributeError):
            pass
        match = RETRY_HINT.search(str(err))
        if match:
            minutes, amount, unit = match.groups()
            seconds = float(amount) / (1000 if unit.lower() == "ms" else 1) + 60 * int(minutes or 0)
            return min(max(seconds, low), high)
        err = err.__cause__ or err.__context__
    return default


def is_hang(exc: BaseException) -> bool:
    """A timeout or a server error (5xx, "deadline exceeded", "unavailable"): the service is overloaded, which takes
    longer to clear than a rate limit (429)."""
    for err in (exc, exc.__cause__):
        if err is None:
            continue
        name = type(err).__name__.lower()
        if any(part in name for part in HANG_ERROR_NAMES):
            return True
        if isinstance(err, TimeoutError):
            return True
        status = getattr(err, "status_code", None) or getattr(err, "code", None)
        if isinstance(status, int) and status >= 500:
            return True
        if "deadline_exceeded" in str(err).lower() or "504" in str(err)[:40]:
            return True
    return False


def is_daily_quota(exc: BaseException) -> bool:
    text = f"{exc} {exc.__cause__ or ''}".lower()
    return is_provider_error(exc) and any(hint in text for hint in DAILY_QUOTA_HINTS)


class ProviderHealth:
    """Thread-safe failure record per model key. `clock` is injectable for tests."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._down_until: dict[str, float] = {}

    def is_down(self, key: str) -> bool:
        with self._lock:
            return self._clock() < self._down_until.get(key, 0.0)

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._down_until.pop(key, None)

    def record_failure(self, key: str, error: BaseException) -> None:
        """Counts `error` against `key` when it is a provider error; trips the key when it has failed enough."""
        if not is_provider_error(error):
            return
        with self._lock:
            now = self._clock()
            if is_daily_quota(error):
                self._trip(key, now, QUOTA_COOLDOWN_SECONDS, "daily quota used up")
                return
            recent = [t for t in self._failures.get(key, []) if now - t <= WINDOW_SECONDS] + [now]
            self._failures[key] = recent
            if len(recent) >= FAILURES_TO_TRIP:
                seconds = HANG_COOLDOWN_SECONDS if is_hang(error) else COOLDOWN_SECONDS
                self._trip(key, now, seconds, f"{len(recent)} failures in {WINDOW_SECONDS:.0f} s")

    def skipped(self) -> dict[str, float]:
        """The models being skipped right now, with the seconds until each is tried again."""
        with self._lock:
            now = self._clock()
            return {key: round(until - now, 1) for key, until in sorted(self._down_until.items()) if until > now}

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._down_until.clear()

    def _trip(self, key: str, now: float, seconds: float, why: str) -> None:
        self._failures.pop(key, None)
        self._down_until[key] = now + seconds
        logger.warning("%s is failing (%s); using the spare provider for the next %.0f s", key, why, seconds)


HEALTH = ProviderHealth()  # one record for the whole process: research runs and chats share what they learn
