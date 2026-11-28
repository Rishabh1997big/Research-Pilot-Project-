"""RA1: the data models of the research agent (spec section 3.3), plus the outline validator and the shapes the LLM
is asked to return.

The graph state stores these models as plain dicts (model_dump()), so the SQLite checkpointer never has to
deserialise custom classes; nodes validate them back with Model.model_validate() where they need the types.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

if TYPE_CHECKING:
    from app.agents.research.config import ResearchConfig

SECTION_ID = re.compile(r"^s\d+$")
SOURCE_ID = re.compile(r"^S\d+$")
PASSAGE_ID = re.compile(r"^P\d+$")
MAX_TITLE_CHARS = 70
MAX_GOAL_CHARS = 300  # goals and subtopics go into every prompt of the run (and into other sections' writer prompts)
MAX_SUBTOPIC_CHARS = 100
MIN_SUBTOPICS = 1
MAX_SUBTOPICS = 6

PageStatus = Literal[
    "ok",
    "http_error",
    "timeout",
    "blocked",
    "paywall",
    "too_large",
    "unsupported_type",
    "empty",
    "unsupported_language",
    "unsafe_url",
    "robots",
    "error",
]
SectionStatus = Literal["pending", "researching", "written", "weak", "no_info", "failed", "skipped"]
SourceStatus = Literal["fetched", "verified", "unverified", "broken"]
Verdict = Literal["yes", "partial", "no", "off_topic", "unchecked"]
ActionType = Literal[
    "add_section",
    "expand_section",
    "shorten_section",
    "replace_sources",
    "remove_section",
    "reorder_sections",
    "clarify",
    "unsupported",
]


class OutlineItem(BaseModel):
    section_id: str  # "s1"
    title: str  # <= 70 chars
    goal: str  # one sentence: what this section must answer
    subtopics: list[str]  # 2-4 short phrases


class SearchHit(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""
    rank: int = 0
    # The page's full text as the search provider read it (Tavily raw content), "" when not supplied. Used only when
    # our own fetch of the page fails for a temporary or access reason (tools/reader.py page_from_search_text).
    page_text: str = ""


class PageResult(BaseModel):
    url: str  # requested
    final_url: str  # after redirects, canonicalised
    status: PageStatus
    http_status: int | None = None
    title: str = ""
    text: str = ""  # clean extracted text, "" unless status == "ok"
    published: str | None = None  # ISO date if found
    content_hash: str = ""  # sha256 of normalised text
    reason: str = ""  # short human-readable reason when not ok


class Passage(BaseModel):
    passage_id: str
    source_id: str
    section_id: str
    text: str  # verbatim from the page, <= passage_max_chars


class Source(BaseModel):
    source_id: str
    url: str
    title: str
    domain: str
    fetched_at: str  # ISO datetime
    content_hash: str
    status: SourceStatus = "fetched"


class SentenceOut(BaseModel):
    """One sentence of structured writer output."""

    text: str
    source_ids: list[str]  # e.g. ["S1", "S4"]; must be non-empty when is_claim
    is_claim: bool = True


class ClaimCheck(BaseModel):
    sentence: str
    source_ids: list[str]
    verdict: Verdict = "unchecked"
    reason: str = ""


class SectionState(BaseModel):
    section_id: str
    status: SectionStatus = "pending"
    queries: list[str] = []
    candidate_urls: list[str] = []  # search hits considered (no ids)
    passages: list[Passage] = []
    raw_text: str = ""  # section text with [S#] markers (the stable form)
    content_hash: str = ""  # sha256(raw_text)
    cited_source_ids: list[str] = []
    claim_checks: list[ClaimCheck] = []
    warnings: list[str] = []  # "single_source", "weak_support", "dropped_claims:3", "drop_reasons:no_source=1,..."
    version: int = 0  # bumped each time the section is (re)written
    search_rounds: int = 0
    instructions: str = ""  # extra instructions from a change request
    excluded_urls: list[str] = []  # urls never to use again (weak sources)
    # Not in the spec's model, needed by the steps that use it:
    fix_rounds: int = 0  # verifier re-research rounds done (RA12)
    word_target: int = 0  # 0 = config.section_words (RA9; change requests set it)


class ChangeAction(BaseModel):
    type: ActionType
    section_id: str | None = None  # target (None for add/clarify/unsupported)
    title: str = ""  # for add_section
    instructions: str = ""  # extra guidance for the writer/searcher
    position: int | None = None  # for add_section / reorder (1-based)
    message: str = ""  # for clarify / unsupported: text for the user


class ChangePlan(BaseModel):
    request_text: str
    actions: list[ChangeAction]
    affected_section_ids: list[str]  # sections that will be re-run or created
    needs_confirmation: bool = True


# ---- shapes the LLM returns (structured output) ----


class TriageResult(BaseModel):
    verdict: Literal["ok", "too_vague", "too_broad", "unsafe", "not_a_topic"]
    reason: str = ""
    suggestions: list[str] = []
    time_sensitive: bool = False
    clean_topic: str = ""


class PlanSection(BaseModel):
    title: str
    goal: str
    subtopics: list[str]


class PlanResult(BaseModel):
    title: str
    sections: list[PlanSection]


class QueryList(BaseModel):
    queries: list[str]


class WriterOutput(BaseModel):
    paragraphs: list[list[SentenceOut]]


class CheckOut(BaseModel):
    i: int
    verdict: Literal["yes", "partial", "no", "off_topic"]
    reason: str = ""


class VerifyOutput(BaseModel):
    checks: list[CheckOut]


class ActionsOut(BaseModel):
    actions: list[ChangeAction]


# ---- validation ----


def validate_outline(items: Iterable[OutlineItem | dict[str, Any]], config: ResearchConfig) -> list[str]:
    """Human-readable problems with an outline; an empty list means it is valid."""
    outline: list[OutlineItem] = []
    problems: list[str] = []
    for number, item in enumerate(items, start=1):
        try:
            outline.append(item if isinstance(item, OutlineItem) else OutlineItem.model_validate(item))
        except Exception:  # noqa: BLE001 - any malformed item is reported, never raised
            problems.append(f"Section {number} is missing a title, goal, subtopics or id.")
    if problems:
        return problems

    if len(outline) < config.min_sections:
        problems.append(f"The outline needs at least {config.min_sections} sections; it has {len(outline)}.")
    if len(outline) > config.max_sections:
        problems.append(f"The outline can have at most {config.max_sections} sections; it has {len(outline)}.")
    seen_titles: set[str] = set()
    seen_ids: set[str] = set()
    for number, item in enumerate(outline, start=1):
        title = " ".join(item.title.split())
        if not title:
            problems.append(f"Section {number} has no title.")
        elif len(title) > MAX_TITLE_CHARS:
            problems.append(f"Section {number}'s title is longer than {MAX_TITLE_CHARS} characters.")
        elif title.lower() in seen_titles:
            problems.append(f"Two sections are called {title!r}; give each section its own title.")
        seen_titles.add(title.lower())
        if not item.goal.strip():
            problems.append(f"Section {number} ({title or 'untitled'}) has no goal.")
        elif len(" ".join(item.goal.split())) > MAX_GOAL_CHARS:
            problems.append(f"Section {number}'s goal is longer than {MAX_GOAL_CHARS} characters.")
        subtopics = [s for s in item.subtopics if s.strip()]
        if not MIN_SUBTOPICS <= len(subtopics) <= MAX_SUBTOPICS:
            problems.append(f"Section {number} needs {MIN_SUBTOPICS} to {MAX_SUBTOPICS} subtopics.")
        elif any(len(" ".join(s.split())) > MAX_SUBTOPIC_CHARS for s in subtopics):
            problems.append(f"Section {number} has a subtopic longer than {MAX_SUBTOPIC_CHARS} characters.")
        if not SECTION_ID.match(item.section_id):
            problems.append(f"Section {number} has an invalid id {item.section_id!r} (expected s1, s2, ...).")
        elif item.section_id in seen_ids:
            problems.append(f"The id {item.section_id} is used twice.")
        seen_ids.add(item.section_id)
    return problems
