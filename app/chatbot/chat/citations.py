"""C1: report chats show the report's own source numbers ([1], [2]) instead of the excerpt markers ([E1], [E2]).

The AI still cites excerpts as [E#] and every check (invalid markers, claim check, guardrail) still works on those; this
runs last, when the answer is saved and returned (app.chatbot.services), so the engine and its checks are unchanged.

For each run of markers after a sentence ("... grew 12% [E2][E4]."):
- an excerpt that cites one report source gives that number;
- an excerpt that cites several gives the number(s) of its sentence that best matches the answer sentence (shared
  numbers count three times, shared words once); with no match, all of its numbers (the excerpt cites them all);
- an excerpt with no web source (the report card) or an unknown excerpt gives nothing, and its marker is removed.
The answer's citations list each number once, with the source's title and link.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.chatbot.models import Citation, Source

_EXCERPT_RUN = re.compile(r"(?:\s*\[E\d+\])+")
_REPORT_MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_WORD = re.compile(r"[a-z][a-z'-]{2,}")
_STOP = frozenset("the and for that with this from are was were has have its into than which also report".split())


def to_report_numbers(answer: str, sources: Iterable[Source]) -> tuple[str, list[Citation]]:
    """`answer` with every [E#] run replaced by the report's [n] numbers, and the citations it now contains."""
    by_excerpt = {s.number: s for s in sources if s.number}
    if "[E" not in answer or not by_excerpt:
        return answer, []
    cited: dict[int, Citation] = {}
    parts: dict[int, list[tuple[str, list[int]]]] = {}  # each excerpt is split into sentences once per answer
    pieces: list[str] = []
    last = 0
    for match in _EXCERPT_RUN.finditer(answer):
        sentence = _last_sentence(answer[last : match.start()])
        pieces.append(answer[last : match.start()])
        numbers: list[int] = []
        for excerpt in (int(n) for n in re.findall(r"\d+", match.group())):
            source = by_excerpt.get(excerpt)
            if source is not None:
                if excerpt not in parts:
                    parts[excerpt] = _cited_parts(source.excerpt)
                numbers += _numbers_for(sentence, source, parts[excerpt])
                _remember(source, cited)
        unique = sorted(set(numbers))
        lead = " " if match.group().startswith((" ", "\t")) and unique else ""
        pieces.append(lead + "".join(f"[{n}]" for n in unique))
        last = match.end()
    pieces.append(answer[last:])
    text = "".join(pieces)
    used = {int(n) for group in _REPORT_MARKER.findall(text) for n in group.split(",")}
    return text, [cited[n] for n in sorted(used) if n in cited]


def strip_report_numbers(text: str) -> str:
    """`text` without [n] citation markers (earlier answers given back to the AI, which cites [E#] only)."""
    return _REPORT_MARKER.sub("", text).replace(" .", ".").replace(" ,", ",")


def _numbers_for(sentence: str, source: Source, parts: list[tuple[str, list[int]]]) -> list[int]:
    ids = list(source.source_ids)
    if len(ids) <= 1 or not source.excerpt:
        return ids
    best, best_score = [], 0
    for part in parts:
        part_ids = [i for i in part[1] if i in ids]
        score = _overlap(sentence, part[0]) if part_ids else 0
        if score > best_score:
            best, best_score = part_ids, score
        elif score == best_score and score > 0:
            best += [i for i in part_ids if i not in best]
    return best or ids


def _cited_parts(excerpt: str) -> list[tuple[str, list[int]]]:
    """The excerpt's sentences with the report numbers cited after each (a sentence without a marker takes the next
    marker found, as the report puts markers at the end of a sentence or a group of sentences)."""
    parts: list[tuple[str, list[int]]] = []
    waiting: list[str] = []
    for sentence in _SENTENCE_END.split(excerpt):
        ids = [int(n) for group in _REPORT_MARKER.findall(sentence) for n in group.split(",")]
        waiting.append(sentence)
        if ids:
            parts += [(text, ids) for text in waiting]
            waiting = []
    return parts


def _overlap(a: str, b: str) -> int:
    numbers = set(_NUMBER.findall(a)) & set(_NUMBER.findall(b))
    words = ({w for w in _WORD.findall(a.lower()) if w not in _STOP}
             & {w for w in _WORD.findall(b.lower()) if w not in _STOP})  # fmt: skip
    return 3 * len(numbers) + len(words)


def _last_sentence(text: str) -> str:
    parts = [p for p in _SENTENCE_END.split(text.strip()) if p.strip()]
    return parts[-1] if parts else text


def _remember(source: Source, cited: dict[int, Citation]) -> None:
    for position, number in enumerate(source.source_ids):
        if number not in cited:
            title = source.source_titles[position] if position < len(source.source_titles) else ""
            url = source.urls[position] if position < len(source.urls) else ""
            cited[number] = Citation(number=number, title=title, url=url)
