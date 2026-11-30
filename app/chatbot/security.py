"""Optional protection for the chatbot routes (RAGBOT_TASKS.md T11): an API key and a rate limit (both off by default).

    API_KEY=...                 every chatbot call needs the header X-API-Key with that value (401 otherwise). The
                                research API uses the same variable and header, so one key protects the whole app.
    RATE_LIMIT_PER_MINUTE=30    at most that many chat messages, uploads and report changes per client per minute (429
                                with a Retry-After header otherwise). 0 or unset = no limit.

Both are read on every request, so they can be changed without code changes. Errors have the standard shape
{"detail": {"code": "E_...", "message": "..."}}.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import threading
import time
from collections import defaultdict, deque

from fastapi import Header, HTTPException, Request, status

WINDOW_SECONDS = 60.0


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    expected = os.environ.get("API_KEY", "").strip()
    if expected and not hmac.compare_digest((x_api_key or "").encode(), expected.encode()):
        detail = {"code": "E_UNAUTHORIZED", "message": "A valid API key is required."}
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail)


class RateLimiter:
    """A sliding one-minute window per client, safe to share between threads."""

    def __init__(self, clock=time.monotonic) -> None:  # noqa: ANN001
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, client: str, limit: int) -> float:
        """0.0 if the call is allowed (and counted), else the seconds until the oldest call leaves the window."""
        if limit <= 0:
            return 0.0
        now = self._clock()
        with self._lock:
            hits = self._hits[client]
            while hits and now - hits[0] >= WINDOW_SECONDS:
                hits.popleft()
            if len(hits) >= limit:
                return WINDOW_SECONDS - (now - hits[0])
            hits.append(now)
            if len(self._hits) > 10_000:  # a long-running server: forget clients that have gone quiet
                for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= WINDOW_SECONDS]:
                    del self._hits[key]
            return 0.0


def _client_key(request: Request, api_key: str | None) -> str:
    """Who is calling: the API key (hashed, never stored) only when keys are switched on and this one is valid;
    otherwise the network address. Without API_KEY any header value was accepted as an identity, so a client that
    sent a new random header with every request was never limited."""
    expected = os.environ.get("API_KEY", "").strip()
    if api_key and expected and hmac.compare_digest(api_key.encode(), expected.encode()):
        return "key:" + hashlib.sha256(api_key.encode()).hexdigest()[:16]
    return "ip:" + (request.client.host if request.client else "unknown")


def rate_limit(request: Request, x_api_key: str | None = Header(default=None)) -> None:
    """Route dependency for the calls that cost something (messages, uploads, report changes)."""
    try:
        limit = int(os.environ.get("RATE_LIMIT_PER_MINUTE", "0") or 0)
    except ValueError:
        limit = 0
    if limit <= 0:
        return
    limiter: RateLimiter = request.app.state.__dict__.setdefault("chatbot_rate_limiter", RateLimiter())
    wait = limiter.check(_client_key(request, x_api_key), limit)
    if wait > 0:
        detail = {"code": "E_RATE_LIMITED", "message": "Too many requests. Please wait a moment and try again."}
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, detail, headers={"Retry-After": str(max(1, math.ceil(wait)))}
        )
