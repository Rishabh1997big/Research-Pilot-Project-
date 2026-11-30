"""Warm-up at start-up (RAGBOT_TASKS.md T13).

The first question after the server starts used to take about 2.4 s extra while the embedding model, the reranker
and the vector store loaded. `chatbot_lifespan` starts a background thread at start-up that does that loading once, so
the first real question is as fast as the next ones. The thread never blocks start-up and never raises: a failing step
is logged and skipped (the first question then simply loads it, as before).

Switch it off with CHATBOT_WARMUP=false (tests do).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from app.chatbot.config import get_settings
from app.chatbot.deps import Components, shared_components

logger = logging.getLogger(__name__)
WARMUP_QUERY = "warm up"
WARMUP_REPORT_ID = "__warmup__"  # matches no report: searching it loads the models and touches nothing


def _find_reranker(retriever: Any) -> Any | None:
    """The reranker inside a stack of retriever layers (reranking -> hybrid -> vector), or None."""
    layer, seen = retriever, 0
    while layer is not None and seen < 8:
        reranker = getattr(layer, "reranker", None)
        if reranker is not None:
            return reranker
        layer, seen = getattr(layer, "inner", None), seen + 1
    return None


def warm_up(components: Components) -> dict[str, float]:
    """Load the embedding model, the vector store and the reranker. Returns the seconds each step took (a failed step is
    left out). Never raises."""
    timings: dict[str, float] = {}

    def step(name: str, action: Callable[[], Any]) -> None:
        started = time.perf_counter()
        try:
            action()
        except Exception:
            logger.exception("Warm-up step %r failed; the first question will load it instead", name)
            return
        timings[name] = round(time.perf_counter() - started, 3)

    if components.embedder is not None:
        step("embedder", lambda: components.embedder.embed_query(WARMUP_QUERY))  # type: ignore[union-attr]
    if components.retriever is not None:
        step("search", lambda: components.retriever.retrieve(WARMUP_QUERY, filters={"report_id": WARMUP_REPORT_ID}))
        reranker = _find_reranker(components.retriever)
        if reranker is not None:
            step("reranker", lambda: reranker.score(WARMUP_QUERY, [WARMUP_QUERY]))
    logger.info("Chatbot warm-up finished: %s", timings or "nothing to warm up")
    return timings


def start_warmup(app: FastAPI, build: Callable[[], Components] = shared_components) -> threading.Thread | None:
    """Start the warm-up thread unless CHATBOT_WARMUP is off. The thread is kept in `app.state.warmup_thread`."""
    if not get_settings().warmup:
        return None

    def run() -> None:
        try:
            warm_up(build())
        except Exception:
            logger.exception("Chatbot warm-up could not start")

    thread = threading.Thread(target=run, name="chatbot-warmup", daemon=True)
    app.state.warmup_thread = thread
    thread.start()
    return thread


@asynccontextmanager
async def chatbot_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI lifespan: warm the chatbot up in the background when the app starts."""
    start_warmup(app)
    yield
