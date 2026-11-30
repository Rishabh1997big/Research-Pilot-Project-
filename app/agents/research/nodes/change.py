"""RA13 (tracker T21): change requests that touch ONLY the affected sections (rule R7).

The runner invokes the finished run's thread with {"change_text": "..."}; the graph then goes
    change (classify + validate) -> change_confirm (interrupt: the human confirms the plan) -> change_apply
    -> dispatch -> section_worker per affected section -> compile -> verify (affected sections only) -> finalize
Classification and confirmation are separate nodes, so resuming after the confirmation never repeats the LLM call.

The cheap LLM turns the request into actions; then the CODE decides (the model never does):
- a section that does not exist (or was just removed) -> clarify, listing the report's sections;
- "make it better", "improve it", "fix it" with no section named -> clarify;
- a request about all sections ("everything", "whole report") -> one clarify asking to confirm a full re-research;
- add_section needs a title (taken from the instructions if empty) that no other section has;
- removing the last section, or going past max_total_sections -> unsupported;
- two actions on one section -> one re-run with the instructions merged; expand on a no-info section -> replace
  sources. Plans with only clarify/unsupported change nothing and do not pause.
What runs: expand = instructions, a longer word target and one extra search round; shorten = rewrite from the
section's existing passages (no search); replace_sources = the section's current URLs excluded, new search, rewrite;
add_section = a new id s{max+1} at the position given (default: the end), full pipeline; remove and reorder change
the outline only. Every other section keeps its exact raw text and hash. finalize records a version entry with the
section hashes before and after.
"""

from __future__ import annotations

import re
from datetime import UTC
from typing import Any

from langchain_core.messages import HumanMessage
from langgraph.types import interrupt

from app.agents.research import events
from app.agents.research.budgets import start_phase
from app.agents.research.deps import Deps
from app.agents.research.errors import (
    E_CHANGE_UNCLEAR,
    E_LIMIT_REACHED,
    BudgetExceeded,
    LLMOutputError,
    LLMUnavailable,
    public_message,
)
from app.agents.research.nodes.writer import word_target
from app.agents.research.prompts import CHANGE_PROMPT
from app.agents.research.schemas import (
    MAX_GOAL_CHARS,
    MAX_TITLE_CHARS,
    ActionsOut,
    ChangeAction,
    ChangePlan,
    SectionState,
)

MAX_CHANGE_CHARS = 1000
MAX_VERSIONS = 50
VAGUE = re.compile(r"\b(make it better|improve it|fix it|make it good|better please)\b", re.IGNORECASE)
NAMES_A_SECTION = re.compile(r"\bsection\s*\d+|\bs\d+\b", re.IGNORECASE)
ALL_SECTIONS = re.compile(r"\b(everything|all (?:the )?sections|whole report|entire report|every section)\b", re.I)
RUNNABLE = {"add_section", "expand_section", "shorten_section", "replace_sources"}
STRUCTURAL = {"remove_section", "reorder_sections"}


# ---- node 1: classify ----


def change_node(state: dict, deps: Deps) -> dict:
    run_id = state["run_id"]
    text = " ".join(str(state.get("change_text") or "").split())
    final_status = (state.get("report") or {}).get("status") or state.get("status") or "completed"
    base = {"change_text": "", "status": final_status}
    if not text or len(text) > MAX_CHANGE_CHARS:
        message = "Please describe the change in 1 to 1000 characters."
        return {**base, "pending_plan": {"type": "clarify", "message": message},
                "error": {"code": E_CHANGE_UNCLEAR, "message": message}}  # fmt: skip
    if len(state.get("change_requests", [])) >= deps.config.max_change_requests:
        return {**base, "pending_plan": None, "error": {"code": E_LIMIT_REACHED,
                                                       "message": public_message(E_LIMIT_REACHED)}}  # fmt: skip

    start_phase(run_id, deps.config, deps.clock, reset_counts=True)
    plan = classify(text, state, deps)
    record = {"request_text": text, "plan": plan.model_dump(), "ts": _now(deps)}
    events.emit(run_id, events.CHANGE_PLAN_READY, affected=plan.affected_section_ids)
    runnable = [a for a in plan.actions if a.type not in ("clarify", "unsupported")]
    if not runnable:
        message = (
            " ".join(a.message for a in plan.actions if a.message) or "Please say which section to change and how."
        )
        kind = "unsupported" if all(a.type == "unsupported" for a in plan.actions) else "clarify"
        requests = [*state.get("change_requests", []), {**record, "outcome": kind}]
        return {**base, "pending_plan": {"type": kind, "message": message}, "change_requests": requests, "error": None}
    plan.needs_confirmation = deps.config.confirm_changes
    return {
        **base,
        "status": "awaiting_change_confirmation" if plan.needs_confirmation else "applying_changes",
        "pending_plan": {"type": "change_plan", **plan.model_dump()},
        "change_requests": [*state.get("change_requests", []), {**record, "outcome": "planned"}],
        "error": None,
    }


def classify(text: str, state: dict, deps: Deps) -> ChangePlan:
    """The validated plan for a request (see the module docstring)."""
    outline = state.get("outline", [])
    listing = "; ".join(f"({i['section_id']}, {n}, {i['title']})" for n, i in enumerate(outline, start=1))
    titles = ", ".join(f"{n}. {i['title']}" for n, i in enumerate(outline, start=1))
    if ALL_SECTIONS.search(text):
        return _only(text, "clarify", f"This would research the whole report again. Do you want that? If not, name "
                                      f"the sections to change ({titles}).")  # fmt: skip
    if VAGUE.search(text) and not NAMES_A_SECTION.search(text):
        return _only(text, "clarify", f"Which section should change, and how? The report has: {titles}.")
    prompt = CHANGE_PROMPT.format(sections=listing, text=text)
    try:
        actions = deps.llm.structured_call(
            "cheap", ActionsOut, [HumanMessage(prompt)], budget=deps.budget(state)
        ).actions
    except (LLMOutputError, LLMUnavailable, BudgetExceeded):
        return _only(text, "clarify", f"The request could not be understood. Which section should change? ({titles})")
    return validate_plan(text, actions, state, deps)


def validate_plan(text: str, actions: list[ChangeAction], state: dict, deps: Deps) -> ChangePlan:
    outline = state.get("outline", [])
    titles = ", ".join(f"{n}. {i['title']}" for n, i in enumerate(outline, start=1))
    count = len(outline)
    out: list[ChangeAction] = []
    merged: dict[str, ChangeAction] = {}
    removed: set[str] = set()  # sections an earlier action of this plan removes
    for action in actions or []:
        action = action.model_copy()
        if action.type in ("clarify", "unsupported"):
            out.append(action)
            continue
        if action.type == "add_section":
            title = " ".join((action.title or action.instructions).split())[:MAX_TITLE_CHARS]
            if not title:
                out.append(ChangeAction(type="clarify", message="What should the new section be called?"))
            elif title.lower() in {i["title"].lower() for i in outline}:
                out.append(ChangeAction(type="clarify", message=f"There is already a section called {title!r}."))
            elif count + 1 > deps.config.max_total_sections:
                out.append(ChangeAction(type="unsupported", message=(
                    f"A report can have at most {deps.config.max_total_sections} sections.")))  # fmt: skip
            else:
                count += 1
                out.append(action.model_copy(update={"title": title, "section_id": None}))
            continue
        section_id = _resolve(action.section_id, outline)
        if section_id is None:
            ref = action.section_id or "?"
            out.append(ChangeAction(type="clarify", message=(
                f"Section {ref} does not exist. The report has sections 1 to {len(outline)}: {titles}.")))  # fmt: skip
            continue
        if section_id in removed:
            out.append(ChangeAction(type="clarify", message=(
                f"Section {section_id} is removed by this request, so it cannot also be changed. "
                "Please ask for one of the two.")))  # fmt: skip
            continue
        if action.type == "remove_section":
            if section_id in merged:
                out.append(ChangeAction(type="clarify", message=(
                    f"Section {section_id} cannot be both changed and removed. Please ask for one of the two.")))
                continue
            if count <= 1:
                out.append(ChangeAction(type="unsupported", message="A report needs at least one section."))
            else:
                count -= 1
                removed.add(section_id)
                out.append(action.model_copy(update={"section_id": section_id}))
            continue
        if action.type == "reorder_sections":
            out.append(action.model_copy(update={"section_id": section_id}))
            continue
        section = state.get("sections", {}).get(section_id, {})
        kind = action.type
        if kind == "expand_section" and section.get("status") == "no_info":
            kind = "replace_sources"
        if section_id in merged:
            previous = merged[section_id]
            instructions = " ".join(x for x in (previous.instructions, action.instructions) if x)
            merged[section_id] = previous.model_copy(update={"instructions": instructions})
        else:
            merged[section_id] = action.model_copy(update={"type": kind, "section_id": section_id})
            out.append(merged[section_id])
    out = [merged[a.section_id] if a.type in RUNNABLE and a.section_id in merged else a for a in out]
    affected = [a.section_id for a in out if a.type in RUNNABLE and a.section_id] + [
        f"new:{a.title}" for a in out if a.type == "add_section"
    ]
    return ChangePlan(request_text=text, actions=out, affected_section_ids=affected)


# ---- node 2: confirm ----


def change_confirm_node(state: dict, deps: Deps) -> dict:
    """The second human-in-the-loop pause. Resume with {"confirm": true} or {"confirm": false}."""
    plan = state.get("pending_plan") or {}
    decision = interrupt({"type": "change_plan", "plan": {k: v for k, v in plan.items() if k != "type"}})
    if isinstance(decision, dict) and decision.get("confirm") is True:
        return {"status": "applying_changes"}
    run_id = state["run_id"]
    final_status = (state.get("report") or {}).get("status") or "completed"
    events.emit(run_id, events.WARNING, code="change_cancelled", message="The change was not applied")
    requests = list(state.get("change_requests", []))
    if requests:
        requests[-1] = {**requests[-1], "outcome": "cancelled"}
    return {"status": final_status, "pending_plan": None, "change_requests": requests}


# ---- node 3: apply ----


def change_apply_node(state: dict, deps: Deps) -> dict:
    config = deps.config
    # The change's own budget starts now, after the confirmation pause: the time a person spends reading the plan
    # must not count against max_run_seconds (it used to, and a slow "yes" turned the changed section into
    # "not researched"). Call limits start again too.
    start_phase(state["run_id"], config, deps.clock, reset_counts=True)
    plan = ChangePlan.model_validate({k: v for k, v in (state.get("pending_plan") or {}).items() if k != "type"})
    outline = [dict(i) for i in state.get("outline", [])]
    sections: dict[str, dict | None] = {}
    plans: dict[str, dict] = {}
    to_run: list[str] = []
    counter = state.get("section_id_counter", 0)
    before = {i["section_id"]: (state.get("sections", {}).get(i["section_id"]) or {}).get("content_hash", "")
              for i in outline}  # fmt: skip
    affected: list[str] = []

    def section_of(section_id: str) -> SectionState:
        raw = sections.get(section_id) or state.get("sections", {}).get(section_id)
        return SectionState.model_validate(raw) if raw else SectionState(section_id=section_id)

    for action in plan.actions:
        if action.type == "add_section":
            counter += 1
            section_id = f"s{counter}"
            item = {"section_id": section_id, "title": action.title,
                    "goal": " ".join(action.instructions.split())[:MAX_GOAL_CHARS]
                    or f"What should a reader know about {action.title}?",
                    "subtopics": [action.title]}  # fmt: skip
            position = _position(action.position, len(outline))
            outline.insert(position, item)
            new = SectionState(section_id=section_id, instructions=action.instructions)
            sections[section_id] = new.model_dump()
            to_run.append(section_id)
            affected.append(section_id)
        elif action.type == "remove_section" and action.section_id:
            outline = [i for i in outline if i["section_id"] != action.section_id]
            sections[action.section_id] = None
        elif action.type == "reorder_sections" and action.section_id:
            item = next((i for i in outline if i["section_id"] == action.section_id), None)
            if item is None:  # removed earlier in this plan (validate_plan prevents it; never crash on it)
                continue
            outline.remove(item)
            outline.insert(_position(action.position, len(outline)), item)
        elif action.type in RUNNABLE and action.section_id:
            section = section_of(action.section_id)
            section.instructions = " ".join(x for x in (section.instructions, action.instructions) if x)[:1000]
            if action.type == "expand_section":
                section.word_target = word_target(config, "expand")
                plans[action.section_id] = {"extra_rounds": 1}
            elif action.type == "shorten_section":
                section.word_target = word_target(config, "shorten")
                plans[action.section_id] = {"extra_rounds": 0}
            else:  # replace_sources
                current = {
                    s.get("url") for sid, s in state.get("sources", {}).items() if sid in section.cited_source_ids
                }
                current |= {
                    state["sources"][p.source_id]["url"]
                    for p in section.passages
                    if p.source_id in state.get("sources", {})
                }
                section.excluded_urls = list(dict.fromkeys([*section.excluded_urls, *sorted(u for u in current if u)]))
                section.passages = []
                plans[action.section_id] = {"extra_rounds": config.max_search_rounds}
            sections[action.section_id] = section.model_dump()
            if action.section_id not in to_run:
                to_run.append(action.section_id)
                affected.append(action.section_id)

    record = {
        "version": state.get("version", 0) + 1,
        "ts": _now(deps),
        "request_text": plan.request_text,
        "affected_section_ids": affected,
        "section_hashes_before": before,
    }
    return {
        "outline": outline,
        "sections": sections,
        "section_plans": plans,
        "sections_to_run": to_run,
        "sections_to_verify": list(to_run),
        "section_id_counter": counter,
        "pending_plan": None,
        "change_record": record,
        "status": "applying_changes",
    }


def finish_change(state: dict, update: dict, now: str) -> dict:
    """finalize: complete the change record with the hashes after the change and keep the last MAX_VERSIONS."""
    record = state.get("change_record")
    if not record:
        return {}
    sections = {**state.get("sections", {})}
    after = {i["section_id"]: (sections.get(i["section_id"]) or {}).get("content_hash", "")
             for i in state.get("outline", [])}  # fmt: skip
    entry = {**record, "version": update.get("version", record["version"]), "ts": now, "section_hashes_after": after}
    requests = list(state.get("change_requests", []))
    if requests:
        requests[-1] = {**requests[-1], "outcome": "applied"}
    events.emit(state["run_id"], events.CHANGE_APPLIED, affected=record["affected_section_ids"])
    return {"versions": [*state.get("versions", []), entry][-MAX_VERSIONS:], "change_record": None,
            "change_requests": requests}  # fmt: skip


# ---- helpers ----


def _resolve(ref: Any, outline: list[dict]) -> str | None:
    """A section id from "s3", "3" or "section 3" (the 1-based index); None when there is no such section."""
    if ref is None:
        return None
    text = str(ref).strip().lower()
    ids = [i["section_id"] for i in outline]
    if text in ids:
        return text
    number = re.fullmatch(r"(?:section\s*)?(\d+)", text)
    if number and 1 <= int(number.group(1)) <= len(outline):
        return ids[int(number.group(1)) - 1]
    return None


def _position(position: int | None, length: int) -> int:
    """A list index from a 1-based position (default and out of range: the end)."""
    if position is None or position < 1 or position > length + 1:
        return length
    return position - 1


def _only(text: str, kind: str, message: str) -> ChangePlan:
    return ChangePlan(request_text=text, actions=[ChangeAction(type=kind, message=message)], affected_section_ids=[])  # type: ignore[arg-type]


def _now(deps: Deps) -> str:
    return deps.clock.now().astimezone(UTC).isoformat(timespec="seconds")
