"""RA6 (tracker T06): the planner. Turns the clean topic into an outline: title, and per section a title, a one
sentence goal and 2 to 4 subtopics. No search queries here: RA8 writes them per section.

Post-processing: ids s1..sn continue after the highest section number ever used in the run (an id is never reused,
also not after a revision); typographic dashes and spaces become plain ones; then validate_outline(). If the outline
has problems the planner is asked once more with the problems in its revision note; if it still fails (or the model
keeps answering in the wrong shape), a fixed fallback outline is used, so a run never dies on planning (warning
planner_fallback). A provider that is down is not hidden: LLMUnavailable ends the run (E_LLM_UNAVAILABLE).
"""

from __future__ import annotations

import logging
import re

from langchain_core.messages import HumanMessage

from app.agents.research import events
from app.agents.research.deps import Deps
from app.agents.research.errors import LLMOutputError
from app.agents.research.prompts import PLANNER_PROMPT
from app.agents.research.schemas import OutlineItem, PlanResult, validate_outline

logger = logging.getLogger(__name__)

# Model output often has typographic hyphens and spaces ("two‑wheeler"); plain ones match more search results.
PLAIN = str.maketrans({**dict.fromkeys("‐‑‒–—−", "-"), **dict.fromkeys("   ", " ")})
PLAN_PREFIX = re.compile(r"^(?:(?:research|report|plan|outline)\s*)+[:\-–]\s*", re.IGNORECASE)
FALLBACK = (
    ("Overview", "What is {topic} and what is its current state?", ["definition and scope", "current state"]),
    ("Key players and drivers", "Who are the main players and what drives {topic}?", ["main players", "drivers"]),
    ("Challenges and risks", "What challenges and risks does {topic} face?", ["challenges", "risks"]),
    ("Outlook", "What is the outlook for {topic}?", ["trends", "forecasts"]),
)


def planner_node(state: dict, deps: Deps) -> dict:
    run_id = state["run_id"]
    topic = state.get("clean_topic") or state["topic"]
    counter = state.get("section_id_counter", 0)
    title, outline, warnings = plan(topic, state.get("revision_note", ""), counter, deps, state)
    highest = max(int(item["section_id"][1:]) for item in outline)
    events.emit(run_id, events.OUTLINE_READY, sections=len(outline))
    for warning in warnings:
        events.emit(run_id, events.WARNING, code=warning, message="The planner's outline was replaced")
    return {
        "title": title,
        "outline": outline,
        "section_id_counter": highest,
        "outline_approved": False,
        "outline_errors": [],
        "revision_note": "",
        "status": "awaiting_outline",
        "warnings": warnings,
    }


def plan(topic: str, revision_note: str, counter: int, deps: Deps, state: dict) -> tuple[str, list[dict], list[str]]:
    """(title, outline dicts, warnings)."""
    config = deps.config
    note = revision_note
    for attempt in range(2):
        prompt = PLANNER_PROMPT.format(
            topic=topic, target=config.target_sections, min=config.min_sections, max=config.max_sections,
            revision_note=note,
        )  # fmt: skip
        try:
            result = deps.llm.structured_call("planner", PlanResult, [HumanMessage(prompt)], budget=deps.budget(state))
        except LLMOutputError:
            break
        outline = to_outline(result, counter)
        problems = validate_outline(outline, config)
        if not problems:
            return report_title(result.title) or topic, [o.model_dump() for o in outline], []
        logger.info("Planner outline problems (attempt %d): %s", attempt + 1, problems)
        note = (f"{revision_note}\n" if revision_note else "") + "Problems in your last outline: " + " ".join(problems)
    return topic, fallback_outline(topic, counter), ["planner_fallback"]


def to_outline(result: PlanResult, counter: int) -> list[OutlineItem]:
    return [
        OutlineItem(
            section_id=f"s{counter + n}",
            title=_tidy(section.title),
            goal=_tidy(section.goal),
            subtopics=[s for s in (_tidy(x) for x in section.subtopics) if s],
        )
        for n, section in enumerate(result.sections, start=1)
    ]


def fallback_outline(topic: str, counter: int) -> list[dict]:
    return [
        OutlineItem(
            section_id=f"s{counter + n}", title=title, goal=goal.format(topic=topic)[:300], subtopics=list(subtopics)
        ).model_dump()
        for n, (title, goal, subtopics) in enumerate(FALLBACK, start=1)
    ]


def report_title(text: str) -> str:
    """The planner's title without words about the plan itself: "Research Report Plan: EVs in India" -> "EVs in
    India" (seen in a live run)."""
    return PLAN_PREFIX.sub("", _tidy(text)).strip()


def _tidy(text: str) -> str:
    return " ".join(text.translate(PLAIN).split())
