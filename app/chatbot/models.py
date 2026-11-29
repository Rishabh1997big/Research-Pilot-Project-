"""Shared data types. These are part of the CONTRACT — do not rename fields.

The trainer's evaluator builds these objects directly, so every module you
write must accept and return exactly these shapes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- RAG types


class Document(BaseModel):
    """A whole source file after loading. `id` must be stable for the same file."""

    id: str
    text: str
    source: str  # file name, e.g. "leave_policy.md"
    metadata: dict[str, Any] = Field(default_factory=dict)


class Chunk(BaseModel):
    """A piece of a Document. `position` is 0, 1, 2 ... in document order."""

    id: str  # must be unique and stable, e.g. f"{doc_id}:{position}"
    doc_id: str
    text: str
    source: str
    position: int
    metadata: dict[str, Any] = Field(default_factory=dict)


class RetrievedChunk(BaseModel):
    """A search hit. Higher `score` = more relevant."""

    chunk: Chunk
    score: float


class Source(BaseModel):
    """What the UI shows under an answer so users can see where it came from."""

    source: str
    chunk_id: str
    score: float | None = None
    snippet: str = ""
    details: str = ""  # a short "where exactly" line, e.g. "PDF · page 3 · indexed 2026-11-06"
    # Report chats only (RAGBOT_TASKS.md T7); empty for ordinary documents.
    section: str = ""  # "Section 3: Government policy"
    urls: list[str] = Field(default_factory=list)  # the web pages this excerpt cites
    number: int | None = None  # the excerpt number the answer cites as [E1], [E2], ...
    # C1: the report's own source numbers this excerpt cites (with their titles), and the excerpt text with its [n]
    # markers (used to turn [E#] into [n]; never sent to clients).
    source_ids: list[int] = Field(default_factory=list)
    source_titles: list[str] = Field(default_factory=list)
    excerpt: str = Field(default="", exclude=True)


class Citation(BaseModel):
    """C1: one of the report's sources cited in a chat answer as [number]."""

    number: int
    title: str = ""
    url: str = ""


class ToolRequest(BaseModel):
    """One tool the AI wants to run, shown to the person who has to approve it."""

    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class PendingApproval(BaseModel):
    """An answer paused until a person approves or denies the tools the AI asked for (see app/chat/approvals.py).

    `approval_id` names the paused answer; it is what the "resolve" call sends back.
    """

    approval_id: str
    question: str  # the user message this answer belongs to
    tool_calls: list[ToolRequest]


class EngineResult(BaseModel):
    """What `ChatEngine.invoke` returns."""

    answer: str
    sources: list[Source] = Field(default_factory=list)
    # Set only when the answer is PAUSED waiting for a person to approve a tool (TOOL_APPROVAL); `answer` then says so.
    pending: PendingApproval | None = None


# --------------------------------------------------------------------------- chat sessions


class Message(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: str = Field(default_factory=utc_now)
    sources: list[Source] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)  # C1, report chats: the [n] in `content`, with links


class Session(BaseModel):
    id: str
    title: str
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    messages: list[Message] = Field(default_factory=list)
    # ResearchPilot (RAGBOT_TASKS.md T6): set when this chat is about one research report ("report mode").
    report_id: str | None = None


class SessionSummary(BaseModel):
    id: str
    title: str
    updated_at: str
    message_count: int
    report_id: str | None = None  # the report this chat is about (report mode); None for an ordinary chat
