"""Keeps AI calls under each provider's per-minute limits, so runs do not hit 429 "rate limit" errors.

Limits come from .env, per provider: GROQ_RPM / GROQ_TPM and GEMINI_RPM / GEMINI_TPM (requests and tokens per minute;
0 = no pacing). Groq's free tier allows 8,000 tokens a minute for openai/gpt-oss-120b (its own response headers say so),
so GROQ_TPM defaults to 7,000; Gemini sends no such numbers, so it is not paced unless you set its limits.

Used by app.llm.provider's fallback wrapper only (a spare provider must exist):
- the primary is used when its last minute has room for the call; otherwise the call goes to the spare at once
  (better than sending it, getting a 429 and switching anyway);
- the spare waits up to MAX_WAIT_SECONDS for room, then the call is sent anyway (the provider has the last word).
Token counts are estimates (characters / 4 for the prompt, plus OUTPUT_TOKENS_GUESS for the reply). Keys are
"provider/model", as in app.llm.health, because providers count limits per model.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

WINDOW_SECONDS = 60.0
OUTPUT_TOKENS_GUESS = 600
MAX_WAIT_SECONDS = 20.0

Limits = Callable[[str], tuple[int, int]]


def limits_from_settings(key: str) -> tuple[int, int]:
    """(requests per minute, tokens per minute) for the provider of `key` from the team settings; 0 = no limit."""
    from app.config import settings

    provider = key.split("/", 1)[0]
    rpm = int(getattr(settings, f"{provider}_rpm", 0) or 0)  # older settings objects without the fields: no pacing
    tpm = int(getattr(settings, f"{provider}_tpm", 0) or 0)
    return max(rpm, 0), max(tpm, 0)


def estimate_tokens(value: Any) -> int:
    """A rough token count for a call's input (messages, a string or a prompt value), plus the reply."""
    if isinstance(value, str):
        text = value
    elif isinstance(value, list | tuple):
        parts = []
        for item in value:
            content = getattr(item, "text", None)
            parts.append(content if isinstance(content, str) else str(getattr(item, "content", item)))
        text = " ".join(parts)
    elif hasattr(value, "to_string"):
        text = value.to_string()
    else:
        text = str(value)
    return len(text) // 4 + OUTPUT_TOKENS_GUESS


class Pacer:
    """Thread-safe record of the calls sent per key in the last WINDOW_SECONDS. Clock, sleep and limits injectable."""

    def __init__(
        self,
        limits: Limits = limits_from_settings,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._limits = limits
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._sent: dict[str, deque[tuple[float, int]]] = {}

    def active(self, key: str) -> bool:
        rpm, tpm = self._limits(key)
        return bool(key) and (rpm > 0 or tpm > 0)

    def try_take(self, key: str, tokens: int) -> bool:
        """True (and the call is counted) when the key's last minute has room for it now; False otherwise."""
        if not self.active(key):
            return True
        with self._lock:
            if self._wait(key, tokens) > 0:
                return False
            self._record(key, tokens)
            return True

    def take(self, key: str, tokens: int, max_wait: float = MAX_WAIT_SECONDS) -> float:
        """Waits until the key has room (at most `max_wait` seconds), counts the call and returns the seconds waited."""
        if not self.active(key):
            return 0.0
        start = self._clock()
        while True:
            with self._lock:
                wait = self._wait(key, tokens)
                left = start + max_wait - self._clock()
                if wait <= 0 or left <= 0:
                    self._record(key, tokens)
                    return self._clock() - start
            self._sleep(min(wait, left))

    async def atake(self, key: str, tokens: int, max_wait: float = MAX_WAIT_SECONDS) -> float:
        if not self.active(key):
            return 0.0
        start = self._clock()
        while True:
            with self._lock:
                wait = self._wait(key, tokens)
                left = start + max_wait - self._clock()
                if wait <= 0 or left <= 0:
                    self._record(key, tokens)
                    return self._clock() - start
            await asyncio.sleep(min(wait, left))

    def reset(self) -> None:
        with self._lock:
            self._sent.clear()

    def _wait(self, key: str, tokens: int) -> float:
        """Seconds until a call of `tokens` fits in both limits (0 = now). Caller holds the lock."""
        rpm, tpm = self._limits(key)
        now = self._clock()
        sent = self._sent.setdefault(key, deque())
        while sent and now - sent[0][0] >= WINDOW_SECONDS:
            sent.popleft()
        waits = [0.0]
        if rpm and len(sent) >= rpm:
            waits.append(sent[len(sent) - rpm][0] + WINDOW_SECONDS - now)
        if tpm and tokens <= tpm:  # a call bigger than the whole limit can never fit: the provider decides
            need = sum(t for _, t in sent) + tokens - tpm
            freed = 0
            for sent_at, used in sent:
                if need <= 0:
                    break
                freed += used
                if freed >= need:
                    waits.append(sent_at + WINDOW_SECONDS - now)
                    break
        return max(waits)

    def _record(self, key: str, tokens: int) -> None:
        self._sent.setdefault(key, deque()).append((self._clock(), tokens))


PACER = Pacer()  # one record for the whole process: research runs and chats share each provider's limits
