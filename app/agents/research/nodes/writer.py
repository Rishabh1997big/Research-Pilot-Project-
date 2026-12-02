"""RA9 (tracker T12): the writer, with "no citation, no claim" enforced in code. The model proposes; code disposes.

    section, stats = write_section(state, section, item, deps)

The model gets the section's passages (in <passage> tags, without any [S#] markers in their text) and returns
sentences with the source ids that support each one (WriterOutput). Then, per sentence, deterministically:
- source ids that are not among THIS section's passages are removed;
- a claim with no valid source id left is dropped;
- every number and year in the sentence must appear in the passages of a cited source, else it is dropped
  (number_mismatch); a sentence marked as "not a claim" may not contain numbers either;
- empty sentences and repeats are dropped;
- more than 40 words copied in a row from one passage are cut to the first 25 words (warning long_quote_trimmed).
If 30% or more of the sentences were dropped, or fewer than 2 claims remain, the writer is asked once more with the
problems listed, and the better of the two answers is kept. Nothing usable at all: status failed with FAILED_TEXT.

raw_text is the stable form of the section: claim sentences end with sorted markers ("... text [S1][S3]."),
sentences are joined by spaces and paragraphs by a blank line. content_hash = sha256(raw_text).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection
from dataclasses import dataclass, field

from langchain_core.messages import HumanMessage

from app.agents.research import events
from app.agents.research.config import ResearchConfig
from app.agents.research.deps import Deps
from app.agents.research.errors import LLMOutputError
from app.agents.research.prompts import FAILED_TEXT, WRITER_FIX, WRITER_PROMPT
from app.agents.research.schemas import OutlineItem, SectionState, SentenceOut, WriterOutput
from app.agents.research.state import cited_ids, text_hash
from app.agents.research.text import strip_footnotes, strip_working_notes

logger = logging.getLogger(__name__)
DRAFT_MARKERS = re.compile(r"\s*\[S\d+(?:\s*,\s*S\d+)*\]")  # internal source markers, removed from the draft

MARKER = re.compile(r"\s*\[S\d+\]")
NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
WORDS = re.compile(r"\w+")
COPY_WORDS = 40
TRIM_WORDS = 25
RETRY_DROP_SHARE = 0.3
MIN_CLAIMS = 2
SENTENCE_END = (".", "!", "?")


@dataclass
class WriteStats:
    total: int = 0
    kept: int = 0
    claims: int = 0
    dropped: dict[str, int] = field(default_factory=dict)
    trimmed: int = 0

    @property
    def dropped_total(self) -> int:
        return sum(self.dropped.values())

    def drop(self, reason: str) -> None:
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def summary(self) -> str:
        reasons = {
            "no_source": "had no valid source id",
            "number_mismatch": "had a number or year that is not in its sources",
            "duplicate": "repeated an earlier sentence",
            "empty": "were empty",
        }
        parts = [f"{count} {reasons.get(reason, reason)}" for reason, count in self.dropped.items()]
        detail = "; ".join(parts) if parts else "too few sentences with sources"
        summary = f"{self.dropped_total} of {self.total} sentences were dropped ({detail})"
        if self.trimmed:  # B6: those sentences were cut off with "..."; ask for them in the writer's own words
            summary += (f"; {self.trimmed} sentences copied more than {COPY_WORDS} words in a row from a passage: say"
                        " them in your own words, keeping every number, name and source id")  # fmt: skip
        return summary


def word_target(config: ResearchConfig, mode: str = "normal") -> int:
    if mode == "expand":
        return min(round(config.section_words * config.expand_factor), config.max_section_words)
    if mode == "shorten":
        return max(round(config.section_words * 0.5), 1)
    return config.section_words


def write_section(state: dict, section: SectionState, item: OutlineItem, deps: Deps) -> tuple[SectionState, WriteStats]:
    """The section written from its passages. No passages: unchanged (it is no_info), and no LLM call."""
    if not section.passages:
        return section, WriteStats()
    budget = deps.budget(state)
    words = section.word_target or deps.config.section_words
    prompt = WRITER_PROMPT.format(
        title=item.title, goal=item.goal, words=words, instructions=section.instructions.strip(),
        other_sections=other_sections(state, item.section_id), passages=format_passages(section),
    )  # fmt: skip
    messages = [HumanMessage(prompt)]

    best: tuple[list[list[str]], WriteStats] | None = None
    for attempt in range(2):
        try:
            output = deps.llm.structured_call("writer", WriterOutput, messages, budget=budget)
        except LLMOutputError:
            logger.warning("Writer gave no usable answer for %s (attempt %d)", section.section_id, attempt + 1)
            output = WriterOutput(paragraphs=[])
        paragraphs, stats = validate_output(output, section)
        # better = more cited claims (filler sentences without a source do not make an answer better); on a tie, fewer
        # sentences cut off with "..."
        if best is None or _rank(stats) > _rank(best[1]):
            best = (paragraphs, stats)
        good = stats.total and stats.dropped_total / stats.total < RETRY_DROP_SHARE and stats.claims >= MIN_CLAIMS
        if good and not stats.trimmed:
            break
        messages = [HumanMessage(prompt + "\n" + WRITER_FIX.format(summary=stats.summary()))]

    paragraphs, stats = best
    return apply_text(section, paragraphs, stats, state["run_id"]), stats


def _rank(stats: WriteStats) -> tuple[int, int, int]:
    return stats.claims, stats.kept, -stats.trimmed


def other_sections(state: dict, section_id: str) -> str:
    """The other outline sections as "title (goal)", so parallel writers do not cover each other's subjects."""
    others = [
        f"{item.get('title', '')} ({item.get('goal', '')})".strip()
        for item in state.get("outline", [])
        if item.get("section_id") != section_id
    ]
    return "; ".join(others) or "none"


def format_passages(section: SectionState) -> str:
    """The passages in data tags. [S#] markers are removed from their text, and a closing tag inside the text is
    neutralised, so quoted web text stays inside its tag."""
    lines = []
    for passage in section.passages:
        text = strip_footnotes(MARKER.sub("", passage.text)).replace("</passage", "&lt;/passage")
        lines.append(f'<passage id="{passage.passage_id}" source="{passage.source_id}">{text}</passage>')
    return "\n".join(lines)


def validate_output(output: WriterOutput, section: SectionState) -> tuple[list[list[str]], WriteStats]:
    """Paragraphs of finished sentences (with markers) and what was dropped."""
    allowed = {p.source_id for p in section.passages}
    # Groq's gpt-oss models often cite the passage ("P8") instead of its source ("S3"): every sentence then had no
    # source and the whole section was removed. A passage id of THIS section names exactly one fetched source.
    source_of_passage = {p.passage_id.upper(): p.source_id for p in section.passages}
    # the ids the model was given: only these can be its working notes ("[P8]", "according to S15"); any other P#/S#
    # in a sentence is real text (a product "(P38)", a car "S500") and stays
    known_ids = allowed | set(source_of_passage)
    numbers_by_source: dict[str, set[str]] = {}
    words_by_passage: list[list[str]] = []
    for passage in section.passages:
        numbers_by_source.setdefault(passage.source_id, set()).update(numbers_in(strip_footnotes(passage.text)))
        words_by_passage.append(WORDS.findall(passage.text.lower()))

    stats = WriteStats()
    seen: set[str] = set()
    paragraphs: list[list[str]] = []
    for paragraph in output.paragraphs:
        kept: list[str] = []
        for sentence in paragraph:
            stats.total += 1
            ids = cited_source_ids(sentence.source_ids, allowed, source_of_passage)
            finished = _check_sentence(sentence, ids, numbers_by_source, words_by_passage, seen, stats, known_ids)
            if finished:
                kept.append(finished)
        if kept:
            paragraphs.append(kept)
    return paragraphs, stats


def cited_source_ids(raw: list[str], allowed: set[str], source_of_passage: dict[str, str]) -> list[str]:
    """The section's source ids a sentence cites, sorted. "S3", "s3" and "[S3]" mean S3; a passage id of this section
    ("P8") means that passage's source. Anything else (an unknown id) is ignored, as before."""
    ids: set[str] = set()
    for value in raw:
        key = value.strip().strip("[]").strip().upper()
        if key in allowed:
            ids.add(key)
        elif key in source_of_passage:
            ids.add(source_of_passage[key])
    return sorted(ids, key=lambda s: int(s[1:]))


def _check_sentence(
    sentence: SentenceOut,
    ids: list[str],
    numbers_by_source: dict[str, set[str]],
    words_by_passage: list[list[str]],
    seen: set[str],
    stats: WriteStats,
    known_ids: Collection[str] = (),
) -> str | None:
    # Models copy non-breaking hyphens (U+2011) from web pages; plain hyphens keep search and number checks consistent.
    # The model's working notes ("(source_ids: [...])", "【P8】", "according to S15") are removed first, so their ids
    # never count as numbers to check and never reach a report. Only ids the model was given count as notes.
    notes_removed = strip_working_notes(strip_footnotes(MARKER.sub("", sentence.text)), known_ids)
    text = " ".join(notes_removed.replace("\u2011", "-").split())
    if not text:
        stats.drop("empty")
        return None
    numbers = numbers_in(text)
    if sentence.is_claim or numbers:
        if not ids:
            stats.drop("no_source")
            return None
        supported = set().union(*(numbers_by_source.get(s, set()) for s in ids))
        if not numbers <= supported:
            stats.drop("number_mismatch")
            return None
    key = text.lower().rstrip(".!? ")
    if key in seen:
        stats.drop("duplicate")
        return None
    seen.add(key)

    words = text.split()
    if len(words) > COPY_WORDS and _copied(WORDS.findall(text.lower()), words_by_passage):
        text = " ".join(words[:TRIM_WORDS]).rstrip(",;:") + "..."
        stats.trimmed += 1

    stats.kept += 1
    if not ids:
        return text
    stats.claims += 1
    markers = "".join(f"[{s}]" for s in ids)
    if text.endswith("..."):
        return f"{text} {markers}"
    if text.endswith(SENTENCE_END):
        return f"{text[:-1].rstrip()} {markers}{text[-1]}"
    return f"{text} {markers}."


def numbers_in(text: str) -> set[str]:
    """Numbers in a text, thousands separators removed: "1,200" -> "1200", "38%" -> "38", "2025" -> "2025"."""
    return {m.replace(",", "").rstrip(".") for m in NUMBER.findall(text)}


def _copied(sentence_words: list[str], words_by_passage: list[list[str]]) -> bool:
    """True when more than COPY_WORDS words in a row appear in one passage."""
    size = COPY_WORDS + 1
    if len(sentence_words) < size:
        return False
    grams = {tuple(sentence_words[i : i + size]) for i in range(len(sentence_words) - size + 1)}
    for words in words_by_passage:
        if any(tuple(words[i : i + size]) in grams for i in range(len(words) - size + 1)):
            return True
    return False


def apply_text(section: SectionState, paragraphs: list[list[str]], stats: WriteStats, run_id: str) -> SectionState:
    warnings = [w for w in section.warnings if not w.startswith(("dropped_claims:", "drop_reasons:", "writer_failed"))]
    if stats.dropped_total:
        warnings.append(f"dropped_claims:{stats.dropped_total}")
        # Why: a section that fails with "dropped_claims:12" would otherwise say nothing about the cause.
        reasons = ",".join(f"{reason}={count}" for reason, count in sorted(stats.dropped.items()))
        warnings.append(f"drop_reasons:{reasons}")
    if stats.trimmed:
        warnings.append("long_quote_trimmed")
    raw_text = "\n\n".join(" ".join(sentences) for sentences in paragraphs)
    if not raw_text or stats.claims == 0:
        warnings.append("writer_failed")
        section.status, section.raw_text = "failed", FAILED_TEXT
    else:
        weak = "single_source" in warnings and stats.dropped_total > 0
        section.status, section.raw_text = ("weak" if weak else "written"), raw_text
    section.cited_source_ids = cited_ids(section.raw_text)
    section.content_hash = text_hash(section.raw_text)
    section.version += 1
    section.warnings = list(dict.fromkeys(warnings))
    # The draft text, so the writing screen can show the section the moment it is ready (Step 2); the report's numbered
    # [1]..[N] citations only exist once every section is written and compiled.
    preview = DRAFT_MARKERS.sub("", section.raw_text).strip()
    events.emit(run_id, events.SECTION_WRITTEN, section_id=section.section_id, status=section.status, preview=preview)
    return section
