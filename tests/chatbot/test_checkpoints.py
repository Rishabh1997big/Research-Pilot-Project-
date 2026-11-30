"""Checkpoints: the saver is optional, per-answer, cleaned up, and never breaks the chat."""

from __future__ import annotations

import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict

import pytest
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.chatbot.chat.checkpoints import build_checkpointer, forget, forget_session, new_thread_id, prune_old
from app.chatbot.config import Settings
from app.chatbot.models import Source


class _State(TypedDict):
    sources: list[Source]


def _settings(tmp_path: Path, mode: str, **extra: Any) -> Settings:
    return Settings(
        data_dir=tmp_path,
        sessions_dir=tmp_path / "s",
        documents_dir=tmp_path / "d",
        vector_dir=tmp_path / "v",
        checkpointing=mode,
        checkpoint_db=tmp_path / "cp.sqlite",
        **extra,
    )


def _snapshot(saver: BaseCheckpointSaver[Any], thread_id: str) -> None:
    """Run a tiny graph once, so `saver` holds real snapshots under `thread_id`."""
    graph = StateGraph(_State)
    graph.add_node("work", lambda state: {"sources": [Source(source="a.md", chunk_id="a:0", score=0.5)]})
    graph.add_edge(START, "work")
    graph.add_edge("work", END)
    graph.compile(checkpointer=saver).invoke({"sources": []}, config={"configurable": {"thread_id": thread_id}})


def _threads(saver: BaseCheckpointSaver[Any]) -> set[str]:
    return {str(c.config["configurable"]["thread_id"]) for c in saver.list(None)}


def test_off_builds_no_saver(tmp_path: Path) -> None:
    assert build_checkpointer(_settings(tmp_path, "off")) is None
    assert not (tmp_path / "cp.sqlite").exists()  # off must not even create the file


def test_unknown_mode_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="CHECKPOINTING"):
        build_checkpointer(_settings(tmp_path, "banana"))


@pytest.mark.parametrize("mode", ["memory", "sqlite"])
def test_saver_stores_and_forgets_snapshots(tmp_path: Path, mode: str) -> None:
    saver = build_checkpointer(_settings(tmp_path, mode))
    assert saver is not None
    _snapshot(saver, "chat-1:aaaa")
    assert _threads(saver) == {"chat-1:aaaa"}
    forget(saver, "chat-1:aaaa")
    assert _threads(saver) == set()


def test_sources_are_saved_and_loaded_without_the_unregistered_type_warning(tmp_path: Path) -> None:
    saver = build_checkpointer(_settings(tmp_path, "sqlite"))
    assert saver is not None
    _snapshot(saver, "chat-1:aaaa")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        item = next(iter(saver.list(None)))
    assert not [w for w in caught if "unregistered" in str(w.message).lower()]
    assert item.checkpoint["channel_values"]["sources"][0].chunk_id == "a:0"


def test_sqlite_snapshots_survive_a_restart(tmp_path: Path) -> None:
    first = build_checkpointer(_settings(tmp_path, "sqlite"))
    assert first is not None
    _snapshot(first, "chat-1:aaaa")
    second = build_checkpointer(_settings(tmp_path, "sqlite"))  # a new server process opening the same file
    assert second is not None
    assert _threads(second) == {"chat-1:aaaa"}


def test_thread_ids_are_unique_per_answer_and_start_with_the_chat_id() -> None:
    ids = {new_thread_id("chat-1") for _ in range(50)}
    assert len(ids) == 50
    assert all(i.startswith("chat-1:") for i in ids)


def test_forget_session_removes_only_that_chats_snapshots(tmp_path: Path) -> None:
    saver = build_checkpointer(_settings(tmp_path, "memory"))
    assert saver is not None
    for thread in ("chat-1:aaaa", "chat-1:bbbb", "chat-2:cccc", "chat-10:dddd"):
        _snapshot(saver, thread)
    assert forget_session(saver, "chat-1") == 2
    assert _threads(saver) == {"chat-2:cccc", "chat-10:dddd"}  # chat-10 must not be caught by the chat-1 prefix


def test_prune_old_removes_only_old_series(tmp_path: Path) -> None:
    saver = build_checkpointer(_settings(tmp_path, "memory"))
    assert saver is not None
    _snapshot(saver, "chat-1:aaaa")
    assert prune_old(saver, keep_days=7) == 0  # just created: kept
    assert prune_old(saver, keep_days=7, now=datetime.now(UTC) + timedelta(days=8)) == 1  # a week later: removed
    assert _threads(saver) == set()


def test_prune_with_zero_days_keeps_everything(tmp_path: Path) -> None:
    saver = build_checkpointer(_settings(tmp_path, "memory"))
    assert saver is not None
    _snapshot(saver, "chat-1:aaaa")
    assert prune_old(saver, keep_days=0, now=datetime.now(UTC) + timedelta(days=999)) == 0


def test_a_broken_saver_never_raises_from_cleanup() -> None:
    class Broken:
        def delete_thread(self, thread_id: str) -> None:
            raise RuntimeError("disk full")

        def list(self, config: Any) -> Any:
            raise RuntimeError("disk full")

    forget(Broken(), "chat-1:aaaa")  # type: ignore[arg-type]
    assert forget_session(Broken(), "chat-1") == 0  # type: ignore[arg-type]
    assert prune_old(Broken(), 7) == 0  # type: ignore[arg-type]


def test_the_snapshot_serializer_has_our_types_registered(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """LangGraph's `with_allowlist` does nothing in its default mode, so the list is given when the saver is built."""
    import logging

    import langgraph.checkpoint.serde.jsonplus as jsonplus

    for mode in ("memory", "sqlite"):
        saver = build_checkpointer(_settings(tmp_path, mode))
        assert saver is not None
        allowed = saver.serde._allowed_msgpack_modules  # type: ignore[attr-defined]
        assert allowed is not True and ("app.chatbot.models", "Source") in allowed
        _snapshot(saver, f"chat-1:{mode}")
        jsonplus._warned_unregistered_types.clear()  # LangGraph warns once per type per process; start fresh
        with caplog.at_level(logging.WARNING):
            list(saver.list(None))
        assert "unregistered" not in caplog.text
