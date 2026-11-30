"""RA1: progress events (spec section 3.4).

    from app.agents.research.events import emit

    emit(run_id, "section_started", section_id="s2")

Every event is {seq, ts, run_id, type, data}. emit() hands it to the current sink: by default an in-memory list
(MemorySink); the runner (RA14) installs a SQLite sink with set_sink(). emit() never raises and never blocks a node for
long: a failing sink is logged and ignored.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel

logger = logging.getLogger(__name__)

RUN_STARTED = "run_started"
TRIAGE_DONE = "triage_done"
OUTLINE_READY = "outline_ready"
OUTLINE_APPROVED = "outline_approved"
SECTION_STARTED = "section_started"
SEARCH_DONE = "search_done"
PAGE_READ = "page_read"
SECTION_WRITTEN = "section_written"
VERIFY_STARTED = "verify_started"
VERIFY_DONE = "verify_done"
REPORT_READY = "report_ready"
CHANGE_PLAN_READY = "change_plan_ready"
CHANGE_APPLIED = "change_applied"
KB_DELIVERED = "kb_delivered"
WARNING = "warning"
ERROR = "error"
CANCELLED = "cancelled"
DONE = "done"
EVENT_TYPES = frozenset(
    {
        RUN_STARTED,
        TRIAGE_DONE,
        OUTLINE_READY,
        OUTLINE_APPROVED,
        SECTION_STARTED,
        SEARCH_DONE,
        PAGE_READ,
        SECTION_WRITTEN,
        VERIFY_STARTED,
        VERIFY_DONE,
        REPORT_READY,
        CHANGE_PLAN_READY,
        CHANGE_APPLIED,
        KB_DELIVERED,
        WARNING,
        ERROR,
        CANCELLED,
        DONE,
    }
)
TERMINAL_TYPES = frozenset({DONE, CANCELLED})


class Event(BaseModel):
    seq: int
    ts: str
    run_id: str
    type: str
    data: dict[str, Any] = {}


class EventSink(Protocol):
    def append(self, run_id: str, type: str, data: dict[str, Any]) -> Event: ...


class MemorySink:
    """Keeps events in memory, numbered per run. Used by tests and when no runner is involved."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: list[Event] = []

    def append(self, run_id: str, type: str, data: dict[str, Any]) -> Event:
        with self._lock:
            seq = 1 + sum(1 for e in self.events if e.run_id == run_id)
            event = Event(seq=seq, ts=now_iso(), run_id=run_id, type=type, data=data)
            self.events.append(event)
            return event

    def for_run(self, run_id: str) -> list[Event]:
        with self._lock:
            return [e for e in self.events if e.run_id == run_id]

    def types(self, run_id: str) -> list[str]:
        return [e.type for e in self.for_run(run_id)]


_sink: EventSink = MemorySink()
_sink_lock = threading.Lock()


def set_sink(sink: EventSink) -> EventSink:
    """Install a sink; returns the previous one (so tests can restore it)."""
    global _sink
    with _sink_lock:
        previous, _sink = _sink, sink
    return previous


def get_sink() -> EventSink:
    return _sink


def emit(run_id: str, type: str, **data: Any) -> None:
    """Record an event. Never raises."""
    try:
        if type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type!r}")
        _sink.append(run_id, type, _plain(data))
    except Exception:
        logger.exception("Could not record event %s for run %s", type, run_id)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _plain(data: dict[str, Any]) -> dict[str, Any]:
    """JSON-safe values only; anything else (an exception object, say) becomes its type name, never its text."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, str | int | float | bool) or value is None:
            out[key] = value
        elif isinstance(value, list | tuple):
            out[key] = [v if isinstance(v, str | int | float | bool) or v is None else str(v) for v in value]
        elif isinstance(value, dict):
            out[key] = _plain(value)
        elif isinstance(value, BaseException):
            out[key] = type(value).__name__
        else:
            out[key] = str(value)
    return out
