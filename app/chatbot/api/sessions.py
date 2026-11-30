"""JSON API for chat sessions: /api/sessions ..."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.api.access import CHAT, Viewer, may_open_report, record, visible
from app.chatbot.deps import get_registry, get_store
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.models import Session, SessionSummary
from app.chatbot.services import forget_chat_data
from app.chatbot.storage.json_store import SessionNotFoundError, SessionStore

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class CreateSession(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    # T6: tie the chat to one research report (report mode). Must be a stored report.
    report_id: str | None = None


class RenameSession(BaseModel):
    title: str = Field(max_length=200)


def _get_or_404(store: SessionStore, session_id: str) -> Session:
    try:
        return store.get(session_id)
    except SessionNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Session not found") from None


@router.get("", response_model=list[SessionSummary])
def list_sessions(request: Request, user: Viewer, store: SessionStore = Depends(get_store)) -> list[SessionSummary]:
    return visible(request, CHAT, store.list(), "id", user)  # G7: only your own chats (all when accounts are off)


@router.post("", response_model=Session, status_code=status.HTTP_201_CREATED)
def create_session(
    request: Request,
    user: Viewer,
    body: CreateSession | None = None,
    store: SessionStore = Depends(get_store),
    registry: ReportRegistry = Depends(get_registry),
) -> Session:
    report_id = body.report_id if body else None
    if report_id is not None and (not registry.exists(report_id) or not may_open_report(request, report_id, user)):
        detail = {"code": "E_REPORT_NOT_FOUND", "message": "That report does not exist. Save the report first."}
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail)
    session = store.create(body.title if body else None, report_id=report_id)
    record(request, CHAT, session.id, user)  # G7: the chat belongs to whoever started it (no-op when off)
    return session


@router.get("/{session_id}", response_model=Session)
def get_session(session_id: str, store: SessionStore = Depends(get_store)) -> Session:
    return _get_or_404(store, session_id)


@router.patch("/{session_id}", response_model=Session)
def rename_session(session_id: str, body: RenameSession, store: SessionStore = Depends(get_store)) -> Session:
    _get_or_404(store, session_id)
    return store.rename(session_id, body.title)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(session_id: str, request: Request, store: SessionStore = Depends(get_store)) -> None:
    _get_or_404(store, session_id)
    store.delete(session_id)
    forget_chat_data(request.app.state, session_id)
