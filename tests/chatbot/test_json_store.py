from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.chatbot.models import Message
from app.chatbot.storage.json_store import DEFAULT_TITLE, SessionNotFoundError, SessionStore


def test_create_writes_one_json_file(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    session = store.create("Hello")
    path = tmp_path / f"{session.id}.json"
    assert path.exists()
    assert json.loads(path.read_text())["title"] == "Hello"


def test_rename_delete_and_list(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    a, b = store.create("A"), store.create("B")
    store.rename(a.id, "Renamed")
    assert {s.title for s in store.list()} == {"Renamed", "B"}
    store.delete(b.id)
    assert [s.id for s in store.list()] == [a.id]
    with pytest.raises(SessionNotFoundError):
        store.get(b.id)


def test_append_messages_sets_title_from_first_question(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    session = store.create()
    assert session.title == DEFAULT_TITLE
    store.append_messages(session.id, Message(role="user", content="How many leave days?"))
    loaded = store.get(session.id)
    assert loaded.title == "How many leave days?"
    assert loaded.messages[0].content == "How many leave days?"


def test_reading_while_another_thread_writes_the_same_chat_never_fails(tmp_path: Path) -> None:
    # On Windows a file open for reading cannot be replaced (PermissionError); reads and writes must not overlap
    store = SessionStore(tmp_path)
    session = store.create("Busy chat")
    problems: list[str] = []

    def writer() -> None:
        for n in range(150):
            try:
                store.append_messages(session.id, Message(role="user", content=f"Question {n}"))
            except Exception as exc:  # noqa: BLE001
                problems.append(f"write: {type(exc).__name__}: {exc}")

    def reader() -> None:
        for _ in range(150):
            try:
                store.get(session.id)
                store.list()
            except Exception as exc:  # noqa: BLE001
                problems.append(f"read: {type(exc).__name__}: {exc}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        for future in [pool.submit(writer), pool.submit(writer)] + [pool.submit(reader) for _ in range(4)]:
            future.result()
    assert problems == []
    assert len(store.get(session.id).messages) == 300


@pytest.mark.parametrize("bad_id", ["../etc/passwd", "abc", "Z" * 32])
def test_rejects_unsafe_ids(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(SessionNotFoundError):
        SessionStore(tmp_path).get(bad_id)
