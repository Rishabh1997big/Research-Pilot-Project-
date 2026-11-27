"""LangGraph checkpoints: optional snapshots of an answer while it is being written (off by default).

Every answer gets its own thread id (`new_thread_id`), so snapshots of different answers never mix and the saved chat
history is never counted twice. A finished answer deletes its snapshots (`forget`); failed or unfinished ones are kept
for inspection or resuming and removed after CHECKPOINT_KEEP_DAYS (`prune_old`). If the saver cannot be built the
caller carries on without it, and a failure while deleting snapshots is logged, never raised.
"""

from __future__ import annotations

import logging
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

from app.chatbot.config import Settings

logger = logging.getLogger(__name__)

ALLOWED_TYPES = [("app.chatbot.models", "Source")]

MODES = ("off", "memory", "sqlite")


def _serializer() -> JsonPlusSerializer:
    """How snapshots are written and read, with our own types registered so LangGraph does not warn about them."""
    return JsonPlusSerializer(allowed_msgpack_modules=ALLOWED_TYPES)


def new_thread_id(session_id: str) -> str:
    """A name for the snapshots of ONE answer: the chat id plus a random suffix, e.g. 'chat-12:a3f9b1c2'.

    The chat id prefix lets us find and remove a chat's leftover snapshots when the chat is deleted.
    """
    return f"{session_id}:{uuid.uuid4().hex[:8]}"


def build_checkpointer(settings: Settings) -> BaseCheckpointSaver[Any] | None:
    """The snapshot saver chosen by CHECKPOINTING in `.env`, or None when it is off.

    memory  kept in RAM: fine for trying things out, forgotten when the server restarts.
    sqlite  kept in a file (CHECKPOINT_DB): survives restarts, so an unfinished answer can be inspected afterwards.
    """
    mode = settings.checkpointing
    if mode == "off" and settings.tool_approval:
        logger.info(
            "TOOL_APPROVAL is set: using in-memory snapshots (set CHECKPOINTING=sqlite to keep them over a restart)"
        )
        mode = "memory"
    if mode == "off":
        return None
    if mode not in MODES:
        raise ValueError(f"Unknown CHECKPOINTING value {mode!r}; use one of: {', '.join(MODES)}")
    saver: BaseCheckpointSaver[Any]
    if mode == "memory":
        saver = MemorySaver(serde=_serializer())
    else:
        path = settings.checkpoint_db or settings.data_dir / "checkpoints.sqlite"
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        saver = SqliteSaver(sqlite3.connect(str(path), check_same_thread=False), serde=_serializer())
    removed = prune_old(saver, settings.checkpoint_keep_days)
    logger.info("Checkpointing is on (%s); removed %d old unfinished answer(s)", mode, removed)
    return saver


def forget(saver: BaseCheckpointSaver[Any], thread_id: str) -> None:
    """Delete the snapshots of a finished answer. Never raises: a clean-up problem must not break a good answer."""
    try:
        saver.delete_thread(thread_id)
    except Exception:
        logger.exception("Could not delete the snapshots of %s", thread_id)


def forget_session(saver: BaseCheckpointSaver[Any], session_id: str) -> int:
    """Delete every kept snapshot series that belongs to one chat (used when the chat is deleted). OUT: how many."""
    prefix = f"{session_id}:"
    try:
        threads = {c.config["configurable"]["thread_id"] for c in saver.list(None)}
        mine = [t for t in threads if str(t).startswith(prefix)]
        for thread_id in mine:
            saver.delete_thread(thread_id)
        return len(mine)
    except Exception:
        logger.exception("Could not delete the snapshots of chat %s", session_id)
        return 0


def prune_old(saver: BaseCheckpointSaver[Any], keep_days: int, now: datetime | None = None) -> int:
    """Delete snapshot series whose newest snapshot is older than `keep_days`. OUT: how many series were removed.

    Only failed or unfinished answers can still be here (finished ones delete themselves), so this is a safety net
    against the database growing for ever. `keep_days <= 0` keeps everything.
    """
    if keep_days <= 0:
        return 0
    cutoff = (now or datetime.now(UTC)) - timedelta(days=keep_days)
    try:
        newest: dict[str, str] = {}
        for item in saver.list(None):
            thread_id = str(item.config["configurable"]["thread_id"])
            stamp = str(item.checkpoint.get("ts", ""))
            newest[thread_id] = max(newest.get(thread_id, ""), stamp)
        old = [t for t, stamp in newest.items() if stamp and datetime.fromisoformat(stamp) < cutoff]
        for thread_id in old:
            saver.delete_thread(thread_id)
        return len(old)
    except Exception:
        logger.exception("Could not remove old snapshots")
        return 0
