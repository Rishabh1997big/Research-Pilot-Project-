"""JSON API for chatting: POST /api/sessions/{id}/messages (whole answer) and .../messages/stream (live answer).

Both call the same chat engine through app/services.py. The stream is Server-Sent Events: `data: {json}` lines, each
followed by a blank line.

Events on the stream:
  {"type": "token", "text": ...}   a piece of the answer; append it to what is on screen
  {"type": "reset"}                clear the text so far (it was only a lead-in to a tool call, or an error happened)
  {"type": "done", "message": ...} always last: the saved assistant message, including its sources
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.chatbot.deps import Components, get_components, get_store
from app.chatbot.errors import classify_exception, new_ref
from app.chatbot.models import Message, PendingApproval
from app.chatbot.security import rate_limit
from app.chatbot.services import (
    ApprovalNotFoundError,
    list_approvals,
    report_ready,
    resolve_approval,
    run_chat_turn_outcome,
    stream_chat_turn,
)
from app.chatbot.storage.json_store import SessionNotFoundError, SessionStore

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sessions", tags=["chat"])


class SendMessage(BaseModel):
    content: str = Field(min_length=1, max_length=8000)

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        """A message of only spaces or line breaks is an empty message: refuse it (422) instead of saving it."""
        # control characters (NUL, escape codes) are removed; line breaks and tabs stay
        value = "".join(ch for ch in value if ch in "\n\t" or unicodedata.category(ch) != "Cc")
        if not value.strip():
            raise ValueError("The message must not be empty")
        return value


class ChatTurn(BaseModel):
    user_message: Message
    assistant_message: Message
    pending: PendingApproval | None = None


class Decision(BaseModel):
    approved: bool


def _require_ready_report(store: SessionStore, components: Components, session_id: str) -> None:
    """A report chat (T6) can only answer once its report is in the knowledge base: 409 with a clear message if not."""
    try:
        report_id = store.get(session_id).report_id
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None
    if report_id and not report_ready(components, report_id):
        detail = {
            "code": "E_REPORT_NOT_INGESTED",
            "message": "This report has not been saved to the knowledge base yet.",
        }
        raise HTTPException(status.HTTP_409_CONFLICT, detail)


@router.post("/{session_id}/messages", response_model=ChatTurn, dependencies=[Depends(rate_limit)])
def send_message(
    session_id: str,
    body: SendMessage,
    store: SessionStore = Depends(get_store),
    components: Components = Depends(get_components),
) -> ChatTurn:
    _require_ready_report(store, components, session_id)
    try:
        outcome = run_chat_turn_outcome(store, components.engine, session_id, body.content)
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None
    return ChatTurn(
        user_message=outcome.user_message, assistant_message=outcome.assistant_message, pending=outcome.pending
    )


@router.get("/{session_id}/approvals", response_model=list[PendingApproval])
def get_approvals(
    session_id: str,
    store: SessionStore = Depends(get_store),
    components: Components = Depends(get_components),
) -> list[PendingApproval]:
    """The answers of this chat that are waiting for a person to approve or deny a tool (empty if none)."""
    try:
        return list_approvals(store, components.engine, session_id)
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None


@router.post("/{session_id}/approvals/{approval_id}", response_model=ChatTurn)
def decide_approval(
    session_id: str,
    approval_id: str,
    body: Decision,
    store: SessionStore = Depends(get_store),
    components: Components = Depends(get_components),
) -> ChatTurn:
    """Approve (`{"approved": true}`) or deny (`false`) a paused answer. The answer then carries on and, when it is
    finished, the question and the answer are saved to the chat. It may pause again if the AI asks for another tool."""
    try:
        outcome = resolve_approval(store, components.engine, session_id, approval_id, body.approved)
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None
    except ApprovalNotFoundError:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Approval not found (it may already have been decided)"
        ) from None
    except Exception as exc:
        ref = new_ref()
        logger.exception("Approval %s of session %s could not be completed (ref %s)", approval_id, session_id, ref)
        code, message = classify_exception(exc)
        detail = {
            "code": code,
            "message": (
                f"The answer could not be completed. {message} "
                f"The decision was applied: please ask the question again (ref {ref})."
            ),
        }
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail) from None
    return ChatTurn(
        user_message=outcome.user_message, assistant_message=outcome.assistant_message, pending=outcome.pending
    )


def _sse(events: Iterator[dict[str, Any]]) -> Iterator[str]:
    for event in events:
        yield f"data: {json.dumps(event)}\n\n"


@router.post("/{session_id}/messages/stream", dependencies=[Depends(rate_limit)])
def stream_message(
    session_id: str,
    body: SendMessage,
    store: SessionStore = Depends(get_store),
    components: Components = Depends(get_components),
) -> StreamingResponse:
    """Streams the answer as Server-Sent Events:
    `{"type": "token", "text": ...}` pieces, `{"type": "reset"}` to clear the text so far,
    then one final `{"type": "done", "message": {...}}` with the saved assistant message (including sources)."""
    _require_ready_report(store, components, session_id)
    try:
        events = stream_chat_turn(store, components.engine, session_id, body.content)
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None
    return StreamingResponse(
        _sse(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
