"""Phase 2 quality: the same fact repeated in two sections is kept once.

Sections are researched and written in parallel, so two writers often state the same fact from the same page (real
runs: "two-wheelers are 70% of vehicles" in both "Market context" and "Key drivers"). The writer prompt now lists the
other sections' subjects, and this step removes what still slips through, deterministically (no model call):

- Two cited sentences are the same fact when they share at least SIMILARITY of their content words (Jaccard) AND
  hold exactly the same numbers ("sales rose 38%" and "sales rose 12%" are different facts).
- The first occurrence in outline order stays. Only sections that this pass (re)wrote lose sentences: a change
  request never edits a section the person did not ask about (the "update only the affected sections" rule).
- A section is never emptied by this step, and a paragraph left without a cited sentence is dropped.
"""

from __future__ import annotations

import re
from typing import Any

from app.agents.research.nodes.writer import numbers_in
from app.agents.research.schemas import SectionState
from app.agents.research.state import cited_ids, text_hash
from app.agents.research.text import join, paragraphs, sentences, source_ids, strip_markers

SIMILARITY = 0.75
WORD = re.compile(r"[a-z][a-z0-9'-]{2,}")
STOP = frozenset(
    "the and for with that this from are was were has have had its their they which into over than about also more "
    "most such these those been being per while would could should will can may not but".split()
)
WRITTEN = ("written", "weak")


def _words(sentence: str) -> frozenset[str]:
    return frozenset(w for w in WORD.findall(strip_markers(sentence).lower()) if w not in STOP)


def _same_fact(a: tuple[frozenset[str], set[str]], b: tuple[frozenset[str], set[str]]) -> bool:
    (words_a, numbers_a), (words_b, numbers_b) = a, b
    if numbers_a != numbers_b or not words_a or not words_b:
        return False
    return len(words_a & words_b) / len(words_a | words_b) >= SIMILARITY


def dedupe_sections(state: dict[str, Any]) -> dict[str, dict]:
    """{section_id: section dict} for the sections that lost a repeated sentence; {} when nothing repeats."""
    order = [item["section_id"] for item in state.get("outline", [])]
    raw_sections = state.get("sections", {})
    requested = state.get("sections_to_verify")
    editable = set(order if requested is None else requested)
    facts: dict[str, list[tuple[frozenset[str], set[str]]]] = {}
    for section_id in order:
        raw = raw_sections.get(section_id) or {}
        if raw.get("status") in WRITTEN:
            facts[section_id] = [
                (_words(s), numbers_in(strip_markers(s)))
                for p in paragraphs(raw.get("raw_text", ""))
                for s in sentences(p)
                if source_ids(s)
            ]

    changed: dict[str, dict] = {}
    for position, section_id in enumerate(order):
        if section_id not in editable or section_id not in facts:
            continue
        # compare with every section that stays as it is, and with the editable ones that come earlier
        others = [
            fact
            for other_position, other in enumerate(order)
            if other != section_id and other in facts and (other not in editable or other_position < position)
            for fact in facts[other]
        ]
        if not others:
            continue
        section = SectionState.model_validate(raw_sections[section_id])
        kept_paragraphs: list[list[str]] = []
        removed = 0
        for paragraph in paragraphs(section.raw_text):
            kept: list[str] = []
            for sentence in sentences(paragraph):
                if source_ids(sentence):
                    fact = (_words(sentence), numbers_in(strip_markers(sentence)))
                    if any(_same_fact(fact, other) for other in others):
                        removed += 1
                        continue
                kept.append(sentence)
            if any(source_ids(s) for s in kept):
                kept_paragraphs.append(kept)
        if not removed or not kept_paragraphs:
            continue  # nothing repeated, or the section would be emptied: keep it whole
        section.raw_text = join(kept_paragraphs)
        section.cited_source_ids = cited_ids(section.raw_text)
        section.content_hash = text_hash(section.raw_text)
        warnings = [w for w in section.warnings if not w.startswith("repeated_facts_removed:")]
        section.warnings = [*warnings, f"repeated_facts_removed:{removed}"]
        changed[section_id] = section.model_dump()
        facts[section_id] = [
            (_words(s), numbers_in(strip_markers(s))) for p in kept_paragraphs for s in p if source_ids(s)
        ]
    return changed
