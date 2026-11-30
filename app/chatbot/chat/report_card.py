"""Report chats: an "About this report" card, so questions about the report itself can be answered.

    card = build_card(chunks)   # a Chunk, or None when the report has no chunks

"How many sources does this report use?", "Which sections does it have?" and "Which websites does it cite?" are
answered by the report's structure, not by its text, so the search never found anything and the chat replied "This is
not in the report". The card is built when the question is asked, from what every stored chunk already carries (report
title, section title and number, and the number, title and URL of each source it cites). Every source of a report is
cited at least once (the report contract), so the card lists all of them. Built from data, not by the AI: counts are
always right and no model call is made.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from app.chatbot.chat.language import ENGLISH_ONLY_REPLY, is_other_language
from app.chatbot.models import Chunk

CARD_KIND = "report_card"
CARD_TITLE = "About this report"
NO_INFO = "no reliable information"


def _website(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def build_card(chunks: list[Chunk]) -> Chunk | None:
    """The card for one report's chunks (None when there are none)."""
    report = [c for c in chunks if (c.metadata or {}).get("kind") == "report"]
    if not report:
        return None
    meta: dict[str, Any] = report[0].metadata
    report_id, title = str(meta.get("report_id", "")), str(meta.get("report_title") or "")

    sections: dict[int, tuple[str, bool]] = {}
    for chunk in report:
        index = int(chunk.metadata.get("section_index") or 0)
        name, empty = sections.get(index, (str(chunk.metadata.get("section_title") or ""), True))
        sections[index] = (name, empty and NO_INFO in chunk.text.lower())

    sources: dict[int, tuple[str, str]] = {}
    for chunk in report:
        m = chunk.metadata
        cited = zip(m.get("source_ids") or [], m.get("source_titles") or [], m.get("source_urls") or [], strict=False)
        for number, name, url in cited:
            sources.setdefault(int(number), (str(name or url), str(url)))
    websites = sorted({_website(url) for _, url in sources.values() if _website(url)})

    lines = [
        f'{CARD_TITLE}: "{title}". It has {len(sources)} sources from {len(websites)} websites and '
        f"{len(sections)} sections.",
        "Websites cited: " + ", ".join(websites) + ".",
        "Sections: " + "; ".join(
            f"{i}. {name}" + (" (no reliable information was found for this section)" if empty else "")
            for i, (name, empty) in sorted(sections.items())
        ) + ".",
        "Sources, numbered as in the report:",
        *(f"Source {n}: {name} ({url})" for n, (name, url) in sorted(sources.items())),
    ]
    numbers = sorted(sources)
    return Chunk(
        id=f"{report_id}:card:0",
        doc_id=f"{report_id}:card",
        source=CARD_TITLE,
        position=0,
        text="\n".join(lines),
        metadata={
            "kind": CARD_KIND,
            "report_id": report_id,
            "report_title": title,
            "section_title": CARD_TITLE,
            "section_index": 0,
            "source_ids": numbers,
            "source_titles": [sources[n][0] for n in numbers],
            "source_urls": [sources[n][1] for n in numbers],
        },
    )


# --------------------------------------------------------------------------- the instant greeting

_THANKS = ("thank", "thx", "ty", "cheers", "appreciate", "great help")
_GOODBYE = ("bye", "goodbye", "see you", "see ya", "cya", "take care", "good night", "talk later", "talk to you later")
_ABOUT = ("who are you", "what are you", "what can you", "what do you do", "how can you help", "help", "your name",
          "introduce yourself", "about yourself")  # fmt: skip


def greeting(message: str, chunks: list[Chunk]) -> str:
    """The instant reply to small talk in a report chat: no search and no AI call (the user's decision; a real model
    answered "hello" with the not-in-the-report reply). Names the report and suggests questions from its sections."""
    text = " ".join(message.lower().split())
    report = [c for c in chunks if (c.metadata or {}).get("kind") == "report"]
    title = str(report[0].metadata.get("report_title") or "") if report else ""
    name = f'the report "{title}"' if title else "this report"
    if is_other_language(message):  # C2: English only for now
        return ENGLISH_ONLY_REPLY.format(name=name)
    if any(word in text for word in _GOODBYE):
        return f"Goodbye! Come back any time with more questions about {name}."
    if any(word in text for word in _THANKS):
        return f"You're welcome! Ask me anything else about {name}."
    seen: dict[int, str] = {}
    for chunk in report:
        index = int(chunk.metadata.get("section_index") or 0)
        if not any(empty in chunk.text.lower() for empty in (NO_INFO, "could not be written")):
            seen.setdefault(index, str(chunk.metadata.get("section_title") or ""))
    examples = [f"What does the report say about {t}?" for _, t in sorted(seen.items()) if t][:3]
    examples.append("How many sources does this report use?")
    suggestions = "\n".join(f"- {e}" for e in examples)
    if any(phrase in text for phrase in _ABOUT):
        return (f"I'm the research assistant for {name}. I answer only from this report, and every answer cites its "
                f"sources. You could ask:\n{suggestions}")  # fmt: skip
    return f"Hi! Ask me anything about {name}. For example:\n{suggestions}"
