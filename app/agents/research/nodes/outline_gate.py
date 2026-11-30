"""RA7 (tracker T11): outline approval, the first human-in-the-loop pause.

The node calls interrupt() with the outline and waits (forever; the checkpointer keeps the run). The run resumes with
graph.invoke(Command(resume=decision), config) where decision is:

    {"action": "approve"}                                  approve the outline as shown
    {"action": "approve", "outline": [OutlineItem, ...]}   approve an edited outline (items without a known
                                                           section_id are new sections and get fresh ids)
    {"action": "revise", "note": "Add a section on policy"}   ask the planner for a new outline
    {"action": "cancel"}

An unusable decision never crashes the run: the node interrupts again with `errors` for the user. After
MAX_INVALID_DECISIONS unusable answers in a row the run fails with E_OUTLINE_INVALID. Revisions are limited to
max_outline_revisions; past that the user is asked to edit the outline or approve it.

Nothing happens before interrupt() that has side effects (rule R6): on resume LangGraph runs the node again from the
top and replays the earlier answers in order.
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from app.agents.research import events, prefetch
from app.agents.research.budgets import start_phase
from app.agents.research.deps import Deps
from app.agents.research.errors import E_OUTLINE_INVALID, public_message
from app.agents.research.schemas import SECTION_ID, validate_outline

MAX_INVALID_DECISIONS = 5
LIMIT_MESSAGE = "Revision limit reached. Edit the outline yourself or approve it."


def outline_gate_node(state: dict, deps: Deps) -> dict:
    config = deps.config
    run_id = state["run_id"]
    outline = list(state.get("outline", []))
    revisions = state.get("outline_revisions", 0)
    errors = list(state.get("outline_errors", []))
    invalid = 0
    prefetch.start(state, deps, outline)  # research while the person reads (a no-op for sections already started)

    while True:
        decision = interrupt(
            {
                "type": "outline_review",
                "outline": outline,
                "revisions_left": max(config.max_outline_revisions - revisions, 0),
                "errors": errors,
            }
        )
        action = decision.get("action") if isinstance(decision, dict) else None

        if action == "cancel":
            events.emit(run_id, events.CANCELLED)
            events.emit(run_id, events.DONE, status="cancelled")
            return {"cancelled": True, "status": "cancelled"}

        if action == "revise":
            note = " ".join(str(decision.get("note") or "").split())
            if revisions >= config.max_outline_revisions:
                errors = [LIMIT_MESSAGE]
            elif not note:
                errors = ["Say what should change in the outline, or edit it yourself."]
            else:
                titles = "; ".join(item["title"] for item in outline)
                return {
                    "outline_revisions": revisions + 1,
                    "revision_note": f"The user asked: {note[:500]}. Previous outline: {titles}",
                    "outline_errors": [],
                    "status": "planning",
                }
            invalid += 1

        elif action == "approve":
            if decision.get("outline") is None:
                approved, counter, problems = outline, state.get("section_id_counter", 0), []
            else:
                approved, counter, problems = normalise(decision.get("outline"), outline, state)
            problems = problems or validate_outline(approved, config)
            if not problems:
                start_phase(run_id, config, deps.clock, counts=state.get("metrics"))
                events.emit(run_id, events.OUTLINE_APPROVED, sections=len(approved))
                return {
                    "outline": approved,
                    "outline_approved": True,
                    "outline_errors": [],
                    "section_id_counter": counter,
                    "sections_to_run": [item["section_id"] for item in approved],
                    "status": "researching",
                }
            errors = problems
            invalid += 1

        else:
            errors = ["Unknown action. Use approve, revise or cancel."]
            invalid += 1

        if invalid >= MAX_INVALID_DECISIONS:
            error = {"code": E_OUTLINE_INVALID, "message": public_message(E_OUTLINE_INVALID)}
            events.emit(run_id, events.ERROR, **error)
            events.emit(run_id, events.DONE, status="failed")
            return {"status": "failed", "error": error}


def normalise(raw: Any, current: list[dict], state: dict) -> tuple[list[dict], int, list[str]]:
    """(outline, section_id_counter, problems). Strings are trimmed; known section ids are kept (each once); every
    other item is a new section with the next id, so an id used earlier in the run is never reused."""
    if not isinstance(raw, list):
        return [], state.get("section_id_counter", 0), ["The outline must be a list of sections."]
    known = {item["section_id"] for item in current}
    counter = max([state.get("section_id_counter", 0), *(int(i[1:]) for i in known if SECTION_ID.match(i))], default=0)
    used: set[str] = set()
    outline: list[dict] = []
    for number, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            return [], counter, [f"Section {number} is not a section."]
        section_id = str(item.get("section_id") or "").strip()
        if section_id not in known or section_id in used:
            counter += 1
            section_id = f"s{counter}"
        used.add(section_id)
        subtopics = item.get("subtopics") or []
        outline.append(
            {
                "section_id": section_id,
                "title": " ".join(str(item.get("title") or "").split()),
                "goal": " ".join(str(item.get("goal") or "").split()),
                "subtopics": [" ".join(str(s).split()) for s in subtopics if str(s).strip()]
                if isinstance(subtopics, list)
                else [],
            }
        )
    return outline, counter, []
