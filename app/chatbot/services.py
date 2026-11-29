"""Use-cases shared by the JSON API and the HTML pages. Complete — no TODOs here."""

from __future__ import annotations

import logging
import re
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.chatbot.chat import guardrails
from app.chatbot.chat.checkpoints import forget_session
from app.chatbot.chat.citations import strip_report_numbers, to_report_numbers
from app.chatbot.chat.engine import ChatEngine
from app.chatbot.chat.memory import forget_memory
from app.chatbot.config import Settings
from app.chatbot.deps import Components
from app.chatbot.errors import friendly_message, new_ref
from app.chatbot.ingest.pipeline import ingest_file, load_document
from app.chatbot.models import Message, PendingApproval
from app.chatbot.storage.json_store import SessionStore

logger = logging.getLogger(__name__)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class TurnOutcome:
    """What one chat turn produced. `pending` is set when the answer is PAUSED waiting for a person to approve a tool:
    nothing is saved to the chat yet (the turn is still in progress), and `assistant_message` says what is waiting."""

    user_message: Message
    assistant_message: Message
    pending: PendingApproval | None = None


class ApprovalNotFoundError(LookupError):
    """The paused answer does not exist: unknown id, another chat's answer, or already decided."""


def _report_kwargs(report_id: str | None) -> dict[str, str]:
    """`report_id` for the engine ONLY when the chat has one, so engines written before T6 keep working (rule R2)."""
    return {"report_id": report_id} if report_id else {}


def _answer_message(result: Any, report_id: str | None) -> Message:
    """The assistant message for an engine result. Report chats (C1): the [E#] excerpt markers become the report's own
    source numbers [n], with a citation (title, link) for each."""
    if not report_id:
        return Message(role="assistant", content=result.answer, sources=result.sources)
    content, citations = to_report_numbers(result.answer, result.sources)
    return Message(role="assistant", content=content, sources=result.sources, citations=citations)


def _history_for_engine(history: list[Message], report_id: str | None) -> list[Message]:
    """Report chats (C1): earlier answers without their [n] markers, so the AI (which cites [E#] only) never copies a
    bare number that points to nothing it was given. Ordinary chats: unchanged."""
    if not report_id:
        return history
    return [_without_report_numbers(m) for m in history]


def _without_report_numbers(message: Message) -> Message:
    if message.role != "assistant" or not message.citations:
        return message
    return message.model_copy(update={"content": strip_report_numbers(message.content)})


def prepare_message(content: str, report_id: str | None) -> tuple[str | None, str]:
    """(blocked reply or None, the text to send and save). Report chats (T6) use the narrower T1 guardrail rules and
    have email addresses replaced instead of the whole message being blocked."""
    blocked = guardrails.input_block(content, report_mode=bool(report_id))
    if blocked or not report_id:
        return blocked, content
    return None, guardrails.redact_emails(content)


def report_ready(components: Components, report_id: str) -> bool:
    """True if the knowledge base holds chunks for this report (a report chat cannot answer before that)."""
    if components.store is None:
        return False
    try:
        return components.store.count({"report_id": report_id}) > 0
    except Exception:
        logger.exception("Could not count the chunks of report %s", report_id)
        return False


def run_chat_turn_outcome(store: SessionStore, engine: ChatEngine, session_id: str, content: str) -> TurnOutcome:
    """Send one user message through the engine. Saves both messages, unless the answer is paused for an approval."""
    session = store.get(session_id)  # raises SessionNotFoundError before we call the engine
    blocked, content = prepare_message(content, session.report_id)
    if blocked:  # never reaches the AI; private data is not saved either
        user_message = Message(role="user", content=guardrails.redact_sensitive(content))
        assistant_message = Message(role="assistant", content=blocked)
        store.append_messages(session_id, user_message, assistant_message)
        return TurnOutcome(user_message, assistant_message)
    user_message = Message(role="user", content=content)
    pending = None
    try:
        history = _history_for_engine(session.messages, session.report_id)
        kwargs = _report_kwargs(session.report_id)
        result = engine.invoke(message=content, history=history, session_id=session_id, **kwargs)
        assistant_message = _answer_message(result, session.report_id)
        pending = getattr(result, "pending", None)
    except Exception as exc:
        ref = new_ref()
        logger.exception("Engine failed for session %s (ref %s)", session_id, ref)
        assistant_message = Message(role="assistant", content=friendly_message(exc, ref))
    if pending is None:  # a paused answer is saved when it is decided, together with the question
        store.append_messages(session_id, user_message, assistant_message)
    return TurnOutcome(user_message, assistant_message, pending)


def run_chat_turn(store: SessionStore, engine: ChatEngine, session_id: str, content: str) -> tuple[Message, Message]:
    """Send one user message through the engine and save both messages."""
    outcome = run_chat_turn_outcome(store, engine, session_id, content)
    return outcome.user_message, outcome.assistant_message


def list_approvals(store: SessionStore, engine: ChatEngine, session_id: str) -> list[PendingApproval]:
    """The answers of this chat that are waiting for a person's decision (empty when approvals are off)."""
    store.get(session_id)  # raises SessionNotFoundError
    lister = getattr(engine, "pending_for_session", None)
    return list(lister(session_id)) if lister is not None else []


def resolve_approval(
    store: SessionStore, engine: ChatEngine, session_id: str, approval_id: str, approved: bool
) -> TurnOutcome:
    """Approve or deny a paused answer and carry it on. When it finishes, the question and the answer are saved.

    The answer may pause again (the AI asked for a second tool): the outcome is then pending again and nothing is saved.
    If the engine fails AFTER the decision was applied (for example the AI service is down when it writes the final
    answer), the error is raised and nothing is saved. The decision is already used up (an approved tool has run), so
    the question has to be asked again; the snapshots stay for inspection until they expire.
    """
    session = store.get(session_id)  # raises SessionNotFoundError
    find, resume = getattr(engine, "pending", None), getattr(engine, "resume", None)
    # An approval id starts with the id of the chat it belongs to, so one chat cannot decide another chat's answer.
    pending = find(approval_id) if find is not None and approval_id.startswith(f"{session_id}:") else None
    if pending is None or resume is None:
        raise ApprovalNotFoundError(approval_id)
    result = resume(approval_id, approved, session_id)
    user_message = Message(role="user", content=pending.question)
    assistant_message = _answer_message(result, session.report_id)
    if result.pending is None:
        store.append_messages(session_id, user_message, assistant_message)
    return TurnOutcome(user_message, assistant_message, result.pending)


def _engine_events(
    engine: ChatEngine, content: str, history: list[Message], session_id: str, report_id: str | None = None
) -> Iterator[dict[str, Any]]:
    """Engine events: real streaming if the engine has `stream`, otherwise the whole answer as one token."""
    stream = getattr(engine, "stream", None)
    if stream is not None:
        yield from stream(message=content, history=history, session_id=session_id, **_report_kwargs(report_id))
        return
    result = engine.invoke(message=content, history=history, session_id=session_id, **_report_kwargs(report_id))
    yield {"type": "token", "text": result.answer}
    yield {"type": "result", "result": result}


def stream_chat_turn(
    store: SessionStore, engine: ChatEngine, session_id: str, content: str
) -> Iterator[dict[str, Any]]:
    """Like `run_chat_turn`, but yields {"type": "token"|"reset"} events and ends with {"type": "done", "message": ...}.

    The session is checked right away (SessionNotFoundError is raised before any streaming starts). If the caller
    stops early, the question and the partial answer are still saved."""
    session = store.get(session_id)
    history = _history_for_engine(session.messages, session.report_id)
    return _stream_turn(store, engine, session_id, content, history, session.report_id)


def _stream_turn(
    store: SessionStore,
    engine: ChatEngine,
    session_id: str,
    content: str,
    history: list[Message],
    report_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    blocked, content = prepare_message(content, report_id)
    if blocked:  # never reaches the AI; private data is not saved either
        user_message = Message(role="user", content=guardrails.redact_sensitive(content))
        assistant_message = Message(role="assistant", content=blocked)
        yield {"type": "token", "text": blocked}
        store.append_messages(session_id, user_message, assistant_message)
        # `user_content` is the text as saved (private data removed), so the page can replace what the person typed
        yield {"type": "done", "message": assistant_message.model_dump(), "user_content": user_message.content}
        return
    user_message = Message(role="user", content=content)
    shown: list[str] = []
    saved = False
    pending = None
    try:
        try:
            assistant_message = Message(role="assistant", content="")
            for event in _engine_events(engine, content, history, session_id, report_id):
                if event["type"] == "result":
                    result = event["result"]
                    assistant_message = _answer_message(result, report_id)
                    pending = getattr(result, "pending", None)
                else:
                    if event["type"] == "token":
                        shown.append(event["text"])
                    elif event["type"] == "reset":
                        shown.clear()
                    yield event
        except Exception as exc:
            logger.exception("Engine failed for session %s", session_id)
            ref = new_ref()
            logger.error("Engine failed for session %s (ref %s)", session_id, ref, exc_info=exc)
            assistant_message = Message(role="assistant", content=friendly_message(exc, ref))
            yield {"type": "reset"}
        saved = True
        if pending is not None:
            yield {"type": "done", "message": assistant_message.model_dump(), "pending": pending.model_dump()}
            return
        store.append_messages(session_id, user_message, assistant_message)
        yield {"type": "done", "message": assistant_message.model_dump()}
    finally:
        if not saved:
            partial = "".join(shown).strip()
            note = "[answer stopped before it finished]"
            store.append_messages(
                session_id, user_message, Message(role="assistant", content=f"{partial}\n\n{note}" if partial else note)
            )


def forget_chat_data(app_state: Any, session_id: str) -> None:
    """When a chat is deleted, also delete what the engine kept about it: the snapshots of its failed or unfinished
    answers (checkpoints) and its conversation memory (summary and facts), if those features are on.

    Uses the components only if they are already built, so deleting a chat never triggers a slow start-up. Anything
    missed here (for example after a restart) is removed by the age-based clean-up for snapshots; memory is only
    reachable through a built store, so it is cleaned the next time the chat's page is used after a restart.
    """
    components = getattr(app_state, "components", None)
    checkpointer = getattr(components, "checkpointer", None)
    if checkpointer is not None:
        forget_session(checkpointer, session_id)
    memory_store = getattr(components, "memory_store", None)
    if memory_store is not None:
        forget_memory(memory_store, session_id)


class UploadError(ValueError):
    pass


@dataclass
class UploadResult:
    filename: str
    indexed: bool
    chunks_indexed: int
    detail: str


def save_and_index_upload(settings: Settings, components: Components, filename: str, data: bytes) -> UploadResult:
    """Save an uploaded file into DOCUMENTS_DIR and index it if ingestion is available."""
    safe_name = _SAFE_NAME.sub("_", Path(filename or "").name).strip("._")
    suffix = Path(safe_name).suffix.lower()
    if not safe_name or suffix not in settings.allowed_upload_suffixes:
        allowed = ", ".join(settings.allowed_upload_suffixes)
        raise UploadError(f"Unsupported file type. Allowed: {allowed}")
    if len(data) > settings.max_upload_bytes:
        raise UploadError("File too large")
    if not data.strip():
        raise UploadError("File is empty")

    # Check the file really can be read BEFORE it goes into the documents folder. Otherwise a corrupt file would be
    # saved, return an error, and then break every later `python -m app.ingest` run.
    with tempfile.TemporaryDirectory() as scratch:
        probe = Path(scratch) / safe_name
        probe.write_bytes(data)
        try:
            load_document(probe)
        except ValueError as exc:
            raise UploadError(str(exc)) from None

    settings.documents_dir.mkdir(parents=True, exist_ok=True)
    path = settings.documents_dir / safe_name
    replaced = path.exists()  # same name as an existing file: the old one is replaced, and we say so
    path.write_bytes(data)

    if not components.can_index:
        missing = ", ".join(sorted(k for k in ("chunker", "embedder", "vector_store") if k in components.missing))
        return UploadResult(safe_name, False, 0, f"Saved. Indexing not available yet ({missing}).")
    assert components.chunker and components.embedder and components.store
    try:
        count = ingest_file(path, chunker=components.chunker, embedder=components.embedder, store=components.store)
    except NotImplementedError as exc:
        return UploadResult(safe_name, False, 0, f"Saved. Indexing not available yet ({exc}).")
    note = " (replaced the earlier file with this name)" if replaced else ""
    return UploadResult(safe_name, True, count, f"Saved and indexed {count} chunks{note}.")
