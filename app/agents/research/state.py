"""RA1: the LangGraph state of the research agent and its reducers.

Values are plain dicts, lists, strings and numbers: a section is SectionState.model_dump(), a source is
Source.model_dump(), an outline item is OutlineItem.model_dump(). The SQLite checkpointer can then save and restore a
run without knowing our classes. Nodes validate what they read with the Pydantic models in schemas.py.

Reducers decide how updates from parallel nodes (one Send branch per section) are combined:
- merge_sections / merge_dicts: per key, the last writer wins for that key, so branches that each return only
  their own section never overwrite each other. A value of None removes the key (a removed section).
- add_unique: appends only strings that are not there yet (warnings).
- add_numbers: sums numbers per key (metrics, e.g. {"searches": 3}).
- keep_max: id counters only ever go up.
"""

from __future__ import annotations

import hashlib
import re
from typing import Annotated, Any, TypedDict

from app.agents.research.schemas import SectionState

CITATION = re.compile(r"\[(S\d+)\]")  # raw section text carries [S1][S3] markers


def merge_sections(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(left or {})
    for key, value in (right or {}).items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged


merge_dicts = merge_sections


def add_unique(left: list[str] | None, right: list[str] | None) -> list[str]:
    """Appends new items. An item "-code" removes "code", and "-prefix*" removes every item starting with "prefix":
    a new pass clears the warnings of the previous one (they used to stick to every later report version)."""
    merged = list(left or [])
    for item in right or []:
        if item.startswith("-") and item.endswith("*"):
            merged = [m for m in merged if not m.startswith(item[1:-1])]
        elif item.startswith("-"):
            merged = [m for m in merged if m != item[1:]]
        elif item not in merged:
            merged.append(item)
    return merged


# Warnings that describe one research pass; dispatch clears them before the next pass.
PASS_WARNINGS_RESET = ["-budget_*", "-verification_*", "-change_not_applied"]


def add_numbers(left: dict[str, float] | None, right: dict[str, float] | None) -> dict[str, float]:
    merged = dict(left or {})
    for key, value in (right or {}).items():
        merged[key] = merged.get(key, 0) + value
    return merged


def keep_max(left: int | None, right: int | None) -> int:
    return max(left or 0, right or 0)


class ResearchState(TypedDict, total=False):
    run_id: str
    topic: str
    clean_topic: str
    time_sensitive: bool
    status: str
    title: str  # the report title from the planner
    triage: dict  # TriageResult.model_dump() when triage did not say ok
    error: dict | None  # {"code", "message", "ref"} when the run failed or was refused

    outline: list[dict]  # OutlineItem dicts, in report order
    outline_approved: bool
    outline_revisions: int
    outline_errors: list[str]  # shown with the next outline review
    revision_note: str  # what the planner is asked to change
    section_id_counter: Annotated[int, keep_max]  # the highest section number ever used in this run

    sections: Annotated[dict[str, dict], merge_sections]  # section_id -> SectionState dict
    sources: Annotated[dict[str, dict], merge_dicts]  # source_id -> Source dict
    passages_counter: Annotated[int, keep_max]
    sources_counter: Annotated[int, keep_max]
    sections_to_run: list[str]  # sections the next research pass works on
    sections_to_verify: list[str]  # sections the next verification pass checks
    section_plans: dict[str, dict]  # per section, how the next pass runs, e.g. {"s3": {"extra_rounds": 1}}

    report: dict | None  # the exported report JSON (spec 3.6)
    version: int
    removed_sources: list[dict]  # {"url", "reason"}
    verification: dict  # summary counts of the last verification

    change_text: str  # a change request waiting to be classified
    change_requests: list[dict]  # every request, with its plan and outcome
    pending_plan: dict | None  # ChangePlan dict waiting for confirmation, or {"type": "clarify", "message"}
    versions: list[dict]  # one record per applied change (RA13)
    change_record: dict | None  # the change being applied: request, affected sections, hashes before

    warnings: Annotated[list[str], add_unique]
    metrics: Annotated[dict[str, float], add_numbers]
    started_at: float
    cancelled: bool


def new_state(topic: str, run_id: str) -> ResearchState:
    """Input for a new run."""
    return {
        "run_id": run_id,
        "topic": topic,
        "clean_topic": "",
        "time_sensitive": False,
        "status": "queued",
        "outline": [],
        "outline_approved": False,
        "outline_revisions": 0,
        "outline_errors": [],
        "revision_note": "",
        "section_id_counter": 0,
        "sections": {},
        "sources": {},
        "passages_counter": 0,
        "sources_counter": 0,
        "sections_to_run": [],
        "sections_to_verify": [],
        "section_plans": {},
        "report": None,
        "version": 0,
        "removed_sources": [],
        "verification": {},
        "change_text": "",
        "change_requests": [],
        "pending_plan": None,
        "versions": [],
        "warnings": [],
        "metrics": {},
        "cancelled": False,
    }


def section_state(state: ResearchState, section_id: str) -> SectionState:
    """The section as a model (a fresh pending one if the state has none yet)."""
    raw = state.get("sections", {}).get(section_id)
    return SectionState.model_validate(raw) if raw else SectionState(section_id=section_id)


def outline_ids(state: ResearchState) -> list[str]:
    return [item["section_id"] for item in state.get("outline", [])]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cited_ids(raw_text: str) -> list[str]:
    """[S#] ids in order of first appearance."""
    return list(dict.fromkeys(CITATION.findall(raw_text)))
