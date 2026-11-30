"""Conversation memory: a summary and facts, so a long chat does not forget its beginning (off by default).

When messages drop out of the history window (HISTORY_MAX_TOKENS), the AI is asked once to fold them into a SUMMARY
(MEMORY_SUMMARY) and explicit FACTS about the user (MEMORY_FACTS). Both are kept per chat in a LangGraph store, deleted
with the chat, and added to the prompt on later messages. The AI is called only when new messages have dropped out
(`covered` remembers how many are already summarised). If the call fails or answers badly, the previous memory is kept.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.store.sqlite import SqliteStore

from app.chatbot.config import Settings

logger = logging.getLogger(__name__)

SUMMARY_KEY = "summary"
FACTS_KEY = "facts"
MAX_SUMMARY_CHARS = 1200
MAX_FACTS = 15
MAX_FACT_CHARS = 150
MAX_MESSAGE_CHARS = 1500

FOLD_INSTRUCTIONS = (
    "You maintain the memory of a chat between a user and an assistant. You are given the memory so far and some "
    "older messages that are about to be forgotten. Return the UPDATED memory as JSON with exactly these keys:\n"
    "{summary_rule}{facts_rule}"
    "Never invent anything: use only what is written below. Reply with the JSON object only, no other text."
)
SUMMARY_RULE = (
    '"summary": a short summary (at most 120 words) of the whole conversation so far: the topics discussed, what '
    "the user asked for and any decisions or answers that still matter. Merge the old summary with the new messages.\n"
)
FACTS_RULE = (
    '"facts": a list (at most 15 short strings) of facts the USER stated about themselves or their situation, such '
    'as their name, team, location, role, preferences or constraints, for example "name: Priya". Keep the old facts '
    "that are still true, add new ones, drop facts the user corrected. Do not store facts about documents or general "
    "knowledge.\n"
)


@dataclass
class ChatMemory:
    """What is remembered about one chat."""

    summary: str = ""
    facts: list[str] = field(default_factory=list)
    covered: int = 0

    def is_empty(self) -> bool:
        return not self.summary and not self.facts


def build_memory_store(settings: Settings) -> BaseStore | None:
    """The long-term memory store, or None when both memory switches are off (the default).

    A file (MEMORY_DB) survives restarts. The sqlite connection is shared by the web server's threads; the store guards
    every use with its own lock.
    """
    if not (settings.memory_summary or settings.memory_facts):
        return None
    path = settings.memory_db or settings.data_dir / "memory.sqlite"
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    store = SqliteStore(conn)
    store.setup()
    logger.info("Conversation memory is on (summary=%s, facts=%s)", settings.memory_summary, settings.memory_facts)
    return store


def in_memory_store() -> BaseStore:
    """A store that lives in RAM only (tests and experiments)."""
    return InMemoryStore()


def _namespace(session_id: str) -> tuple[str, ...]:
    return ("chat", session_id)


def load_memory(store: BaseStore, session_id: str) -> ChatMemory:
    """What is remembered about this chat (empty if nothing yet)."""
    summary = store.get(_namespace(session_id), SUMMARY_KEY)
    facts = store.get(_namespace(session_id), FACTS_KEY)
    return ChatMemory(
        summary=str(summary.value.get("text", "")) if summary else "",
        facts=[str(f) for f in facts.value.get("items", [])] if facts else [],
        covered=int(summary.value.get("covered", 0)) if summary else 0,
    )


def save_memory(store: BaseStore, session_id: str, memory: ChatMemory) -> None:
    store.put(_namespace(session_id), SUMMARY_KEY, {"text": memory.summary, "covered": memory.covered})
    store.put(_namespace(session_id), FACTS_KEY, {"items": memory.facts})


def forget_memory(store: BaseStore, session_id: str) -> None:
    """Delete everything remembered about a chat (used when the chat is deleted). Never raises."""
    try:
        for key in (SUMMARY_KEY, FACTS_KEY):
            store.delete(_namespace(session_id), key)
    except Exception:
        logger.exception("Could not delete the memory of chat %s", session_id)


def render_memory(memory: ChatMemory) -> str:
    """The memory as text for the prompt ("" when there is nothing to say)."""
    parts = []
    if memory.summary:
        parts.append(f"Summary of the earlier conversation:\n{memory.summary}")
    if memory.facts:
        parts.append("Known facts about the user:\n" + "\n".join(f"- {fact}" for fact in memory.facts))
    return "\n\n".join(parts)


def _transcript(messages: list[AnyMessage]) -> str:
    lines = []
    for message in messages:
        role = "User" if message.type == "human" else "Assistant" if message.type == "ai" else None
        if role and message.text.strip():
            lines.append(f"{role}: {message.text.strip()[:MAX_MESSAGE_CHARS]}")
    return "\n".join(lines)


def _parse(reply: str) -> dict[str, Any] | None:
    """The JSON object in the AI's reply, or None if there is not a usable one."""
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(reply[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _clean_facts(items: Any) -> list[str]:
    """At most MAX_FACTS short, distinct, non-empty strings (anything else the AI sent is ignored)."""
    if not isinstance(items, list):
        return []
    seen: set[str] = set()
    facts: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())[:MAX_FACT_CHARS]
        if text and text.lower() not in seen:
            seen.add(text.lower())
            facts.append(text)
    return facts[:MAX_FACTS]


def fold_into_memory(
    llm: BaseChatModel,
    memory: ChatMemory,
    older: list[AnyMessage],
    *,
    summary: bool,
    facts: bool,
) -> ChatMemory | None:
    """Fold `older` (messages about to be forgotten) into `memory` with one AI call.

    OUT: the updated memory, or None if the call failed or the answer was unusable (the caller then keeps `memory`
    as it is and tries again next time, so the chat never breaks).
    """
    instructions = FOLD_INSTRUCTIONS.format(
        summary_rule=SUMMARY_RULE if summary else "", facts_rule=FACTS_RULE if facts else ""
    )
    shown = []
    if summary:
        shown.append(f"Summary so far: {memory.summary or '(none yet)'}")
    if facts:
        shown.append("Facts so far: " + (json.dumps(memory.facts) if memory.facts else "(none yet)"))
    shown.append(f"Older messages to fold in:\n{_transcript(older)}")
    try:
        reply = llm.invoke([SystemMessage(content=instructions), HumanMessage(content="\n\n".join(shown))])
    except Exception:
        logger.exception("Updating the conversation memory failed; keeping the previous memory")
        return None
    data = _parse(reply.text)
    if data is None:
        logger.warning("The memory update was not valid JSON; keeping the previous memory")
        return None
    return ChatMemory(
        summary=str(data.get("summary", "")).strip()[:MAX_SUMMARY_CHARS] if summary else memory.summary,
        facts=_clean_facts(data.get("facts")) if facts else memory.facts,
        covered=memory.covered + len(older),
    )
