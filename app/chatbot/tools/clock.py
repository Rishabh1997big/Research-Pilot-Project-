"""The `current_datetime` tool: the machine's local date and time (ISO 8601, with its time zone)."""

from __future__ import annotations

from datetime import datetime

from langchain_core.tools import tool


@tool
def current_datetime() -> str:
    """Get the current local date and time in ISO 8601 format, for example 2026-10-30T14:05:09+05:30.
    Use it whenever the user asks about today's date, the current time or how long until or since a date."""
    return datetime.now().astimezone().isoformat(timespec="seconds")
