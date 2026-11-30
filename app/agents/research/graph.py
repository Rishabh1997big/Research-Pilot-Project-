"""RA10 (tracker T03): the research graph: one resumable LangGraph with parallel sections and hard limits.

    from app.agents.research.graph import build_graph, config_for

    graph = build_graph(config, checkpointer=make_checkpointer(config.checkpoint_db))
    graph.invoke(new_state(topic, run_id), config_for(run_id, config))           # pauses at the outline review
    graph.invoke(Command(resume={"action": "approve"}), config_for(run_id, config))

    START -> triage -> (ok) planner -> outline_gate -> (revise) planner
                    \\-> (needs_clarification | refused | invalid) END     |-> (approved) dispatch
    dispatch --Send per section--> section_worker [queries -> search -> read -> (more rounds) -> write]
    section_worker (all done) -> compile -> (verify_enabled) verify -> finalize -> END
                                         \\-> finalize -> END
    START -> (a change request waits in change_text) change -> (confirmed) dispatch ... (RA13)

Dependencies (LLM, search, page fetcher, clock) are injected, so tests pass fakes. Every node's LLM usage is added
to the run's metrics.

Budgets: section_worker checks the run budget before it starts. Out of time or calls, it marks its section skipped
(SKIPPED_TEXT); a section that runs out midway keeps what it already wrote, or is skipped. The graph still compiles
and finalizes, so the user gets a report (completed_with_warnings). Cancellation (RunCancelled) is not caught: it
ends the run, and the checkpoint keeps the sections that had finished.

Isolation: any other exception inside a section_worker is logged with a ref and turns only that section into failed
(FAILED_TEXT, warning section_error).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from app.agents.research import events
from app.agents.research.budgets import Clock
from app.agents.research.config import ResearchConfig
from app.agents.research.deps import Deps, PageFetcher, make_deps
from app.agents.research.errors import (
    E_LLM_UNAVAILABLE,
    BudgetExceeded,
    LLMUnavailable,
    RunCancelled,
    new_ref,
    public_message,
)
from app.agents.research.export import deliver_to_kb
from app.agents.research.llm import LLMFactory
from app.agents.research.nodes.change import change_apply_node, change_confirm_node, change_node, finish_change
from app.agents.research.nodes.compile import checked_report, compile_node
from app.agents.research.nodes.outline_gate import outline_gate_node
from app.agents.research.nodes.planner import planner_node
from app.agents.research.nodes.section import outline_item, research_section
from app.agents.research.nodes.triage import triage_node
from app.agents.research.nodes.verify import verify_node
from app.agents.research.nodes.writer import write_section
from app.agents.research.prompts import FAILED_TEXT, FIXED_TEXTS, SKIPPED_TEXT
from app.agents.research.schemas import SectionState
from app.agents.research.state import PASS_WARNINGS_RESET, ResearchState, add_numbers, text_hash
from app.llm.health import suggested_wait
from app.llm.usage import track_usage
from app.tools.search import SearchProvider

logger = logging.getLogger(__name__)

RECURSION_LIMIT = 100
SECTION_PAYLOAD_KEYS = (
    "run_id",
    "topic",
    "clean_topic",
    "time_sensitive",
    "outline",
    "sections",
    "sources",
    "sources_counter",
    "passages_counter",
    "metrics",
    "section_plans",
    "change_record",  # set during a change pass: a section that cannot be changed keeps its text
)
SEVERE_STATUSES = {"no_info", "failed", "skipped", "weak"}
SEVERE_WARNINGS = ("budget_", "verification_")  # a failed KB delivery is only a warning (RA16)


def build_graph(
    config: ResearchConfig,
    *,
    checkpointer: BaseCheckpointSaver | None = None,
    llm_factory: LLMFactory | None = None,
    search: SearchProvider | None = None,
    fetcher: PageFetcher | None = None,
    clock: Clock | None = None,
    deps: Deps | None = None,
) -> CompiledStateGraph:
    deps = deps or make_deps(config, llm_factory=llm_factory, search=search, fetcher=fetcher, clock=clock)

    builder = StateGraph(ResearchState)
    builder.add_node("triage", _node(triage_node, deps))
    builder.add_node("planner", _node(planner_node, deps))
    builder.add_node("outline_gate", _node(outline_gate_node, deps))
    builder.add_node("dispatch", _node(dispatch_node, deps))
    builder.add_node("section_worker", lambda payload: section_worker(payload, deps))
    builder.add_node("compile", _node(compile_node, deps))
    builder.add_node("verify", _node(verify_node, deps))
    builder.add_node("finalize", _node(finalize_node, deps))
    builder.add_node("change", _node(change_node, deps))
    builder.add_node("change_confirm", _node(change_confirm_node, deps))
    builder.add_node("change_apply", _node(change_apply_node, deps))

    builder.add_conditional_edges(START, _route_start, ["triage", "change"])
    builder.add_conditional_edges("triage", _after_triage, ["planner", END])
    builder.add_edge("planner", "outline_gate")
    builder.add_conditional_edges("outline_gate", _after_gate, ["dispatch", "planner", END])
    builder.add_conditional_edges("dispatch", _fan_out, ["section_worker", "compile"])
    builder.add_edge("section_worker", "compile")
    builder.add_conditional_edges("compile", lambda s: "verify" if deps.config.verify_enabled else "finalize",
                                  ["verify", "finalize"])  # fmt: skip
    builder.add_edge("verify", "finalize")
    builder.add_edge("finalize", END)
    builder.add_conditional_edges("change", _after_change, ["change_confirm", "change_apply", END])
    builder.add_conditional_edges(
        "change_confirm", lambda s: "change_apply" if s.get("status") == "applying_changes" else END,
        ["change_apply", END],
    )  # fmt: skip
    builder.add_conditional_edges(
        "change_apply", lambda s: "dispatch" if s.get("sections_to_run") else "compile", ["dispatch", "compile"]
    )
    return builder.compile(checkpointer=checkpointer)


def config_for(run_id: str, config: ResearchConfig, topic: str = "") -> RunnableConfig:
    """The LangGraph config of a run: thread, tracing metadata (never the raw topic), concurrency, recursion limit.

    The run id goes into the metadata as research_run_id, not run_id: LangGraph reads metadata["run_id"] itself and,
    when it matches a stored checkpoint, treats the call as a replay and ignores new input (a change request would
    silently do nothing)."""
    return {
        "configurable": {"thread_id": run_id},
        "metadata": {
            "research_run_id": run_id,
            "version_tag": config.version_tag,
            "verify_enabled": config.verify_enabled,
            "topic_hash": hashlib.sha1(topic.encode("utf-8"), usedforsecurity=False).hexdigest() if topic else "",
        },
        "tags": ["research", config.version_tag],
        "max_concurrency": config.section_concurrency,
        "recursion_limit": RECURSION_LIMIT,
    }


# ---- routing ----


def _route_start(state: dict) -> str:
    return "change" if state.get("change_text") else "triage"


def _after_triage(state: dict) -> str:
    return "planner" if state.get("status") == "planning" else END


def _after_gate(state: dict) -> str:
    if state.get("outline_approved"):
        return "dispatch"
    return "planner" if state.get("status") == "planning" else END


def _after_change(state: dict) -> str:
    plan = state.get("pending_plan") or {}
    if plan.get("type") != "change_plan":
        return END  # nothing to change: a clarifying question, an unsupported request, or a refused one
    return "change_confirm" if plan.get("needs_confirmation") else "change_apply"


def _fan_out(state: dict) -> list[Send] | str:
    outline = {item["section_id"] for item in state.get("outline", [])}
    ids = [sid for sid in state.get("sections_to_run", []) if sid in outline]
    if not ids:
        return "compile"
    snapshot = {key: state.get(key) for key in SECTION_PAYLOAD_KEYS}
    return [Send("section_worker", {**snapshot, "section_id": sid}) for sid in ids]


# ---- nodes ----


def _node(fn: Callable[[dict, Deps], dict], deps: Deps) -> Callable[[dict], dict]:
    """fn(state, deps), with the LLM calls and tokens it used added to the run's metrics."""

    def run(state: dict) -> dict:
        with track_usage() as usage:
            update = fn(state, deps)
        used = {k: v for k, v in usage.as_metrics().items() if v}
        if used:
            update = {**update, "metrics": add_numbers(update.get("metrics"), used)}
        return update

    run.__name__ = getattr(fn, "__name__", "node")
    return run


def dispatch_node(state: dict, deps: Deps) -> dict:
    """Prepare the sections the next pass researches; the conditional edge then sends one worker per section."""
    sections: dict[str, dict] = {}
    for section_id in state.get("sections_to_run", []):
        raw = state.get("sections", {}).get(section_id)
        section = SectionState.model_validate(raw) if raw else SectionState(section_id=section_id)
        section.status = "pending"
        sections[section_id] = section.model_dump()
    return {"sections": sections, "sections_to_verify": list(state.get("sections_to_run", [])), "status": "researching",
            "warnings": PASS_WARNINGS_RESET}  # fmt: skip


def section_worker(payload: dict, deps: Deps) -> dict:
    """Research and write one section (RA8 + RA9). Returns only that section's keys."""
    run_id, section_id = payload["run_id"], payload["section_id"]
    budget = deps.budget(payload)
    started = deps.clock.monotonic()
    raw = payload.get("sections", {}).get(section_id)
    section = SectionState.model_validate(raw) if raw else SectionState(section_id=section_id)
    update: dict[str, Any] = {"warnings": []}
    # In a change pass a section that already had text keeps it when the change cannot be done (out of budget,
    # the model down, an error, nothing found): a failed edit must never destroy a good section.
    previous = _previous_text(payload, section)

    try:
        budget.check()
        if budget.exhausted():
            raise BudgetExceeded()
    except BudgetExceeded:
        if previous is not None:
            return _kept(previous, run_id, update, "budget_exceeded")
        return _skipped(section, run_id, update)

    plan = (payload.get("section_plans") or {}).get(section_id, {})
    work = None
    with track_usage() as usage:
        try:
            work = research_section(payload, section_id, deps, rounds=plan.get("extra_rounds"))
            section = work.section
            if work.budget_hit:
                update["warnings"].append("budget_exceeded")
            if section.status != "no_info":
                item = outline_item(payload, section_id)
                section, stats = _write_with_one_retry(payload, section, item, deps, budget)
                update["metrics"] = {"claims_total": stats.total, "claims_dropped": stats.dropped_total}
        except RunCancelled:
            raise
        except BudgetExceeded:
            if section.raw_text and section.status in ("written", "weak") and section.raw_text != SKIPPED_TEXT:
                update["warnings"].append("budget_exceeded")
            elif previous is not None:
                return _kept(previous, run_id, update, "budget_exceeded", work)
            else:
                return _skipped(section, run_id, update, work)
        except LLMUnavailable:
            section = _failed(section, run_id, "llm_unavailable")
        except Exception:
            ref = new_ref()
            logger.exception("Section %s of run %s failed [ref %s]", section_id, run_id, ref)
            section = _failed(section, run_id, "section_error")
        if previous is not None and section.status in ("failed", "no_info", "skipped"):
            reason = next((w for w in ("llm_unavailable", "section_error") if w in section.warnings), "no_new_evidence")
            return _kept(previous, run_id, update, reason, work)

    metrics = add_numbers(update.get("metrics"), {k: v for k, v in usage.as_metrics().items() if v})
    if work is not None:
        metrics = add_numbers(metrics, work.metrics)
        update["sources"] = work.sources
        update.update(work.counters)
    metrics[f"section_seconds.{section_id}"] = round(deps.clock.monotonic() - started, 3)
    update["metrics"] = metrics
    update["sections"] = {section_id: section.model_dump()}
    return update


WRITE_RETRY_WAIT_S = 8.0


def _write_with_one_retry(payload: dict, section: Any, item: Any, deps: Deps, budget: Any) -> tuple[Any, Any]:
    """write_section(), once more after WRITE_RETRY_WAIT_S when no AI service could answer.

    The spare provider has already been tried by then, so both were unavailable at that moment, most often a
    per-minute rate limit that clears within seconds. Without this the section's searching and reading was thrown
    away and the section failed. A failed write leaves `section` unchanged, so the second try starts clean. Not retried
    when the run is out of time; a second failure is raised as before."""
    try:
        return write_section(payload, section, item, deps)
    except LLMUnavailable as exc:
        if budget.exhausted():
            raise
        wait = suggested_wait(exc, default=WRITE_RETRY_WAIT_S)  # the seconds the provider asked for, 2 to 20
        logger.warning("No AI service could write section %s; trying once more in %.0f s", section.section_id,
                       wait)  # fmt: skip
        deps.clock.sleep(wait)
        if budget.exhausted():
            raise
    return write_section(payload, section, item, deps)


def finalize_node(state: dict, deps: Deps) -> dict:
    run_id = state["run_id"]
    sections = [state.get("sections", {}).get(item["section_id"], {}) for item in state.get("outline", [])]
    budget = deps.budget(state)
    latency = round(budget.elapsed(), 3)
    llm_down = sections and all(
        s.get("status") == "failed" and "llm_unavailable" in s.get("warnings", []) for s in sections
    )
    if llm_down:
        error = {"code": E_LLM_UNAVAILABLE, "message": public_message(E_LLM_UNAVAILABLE)}
        events.emit(run_id, events.ERROR, **error)
        events.emit(run_id, events.DONE, status="failed")
        return {"status": "failed", "error": error, "metrics": {"latency_s": latency}}

    severe = any(s.get("status") in SEVERE_STATUSES for s in sections) or any(
        w.startswith(SEVERE_WARNINGS) for w in state.get("warnings", [])
    )
    status = "completed_with_warnings" if severe else "completed"
    version = state.get("version", 0) + 1
    metrics = add_numbers(state.get("metrics"), {"latency_s": latency})
    final = {**state, "status": status, "version": version, "metrics": metrics}
    report = checked_report(final, deps.config, now=deps.clock.now().isoformat(timespec="seconds"))
    update: dict[str, Any] = {
        "status": status,
        "version": version,
        "report": report,
        "metrics": {"latency_s": latency},
        "sections_to_run": [],
        "section_plans": {},
        "error": None,
    }
    now = deps.clock.now().isoformat(timespec="seconds")
    update.update(finish_change({**state, **final}, update, now))
    if deps.config.kb_mode != "off":
        # The WHOLE report after every completion: citation numbers may have been renumbered by a change.
        delivered, code = deliver_to_kb(
            report, deps.config, ingest=deps.extra.get("kb_ingest"), client=deps.extra.get("kb_client"),
            sleep=deps.clock.sleep,
        )  # fmt: skip
        if delivered:
            update["warnings"] = ["-kb_*"]  # an earlier failed delivery is fixed now
            events.emit(run_id, events.KB_DELIVERED, version=version)
        else:
            update["warnings"] = [code]
            events.emit(run_id, events.WARNING, code=code, message="The report could not be sent to the chatbot")
    events.emit(run_id, events.REPORT_READY, version=version)
    events.emit(run_id, events.DONE, status=update["status"])
    return update


def _previous_text(payload: dict, section: SectionState) -> SectionState | None:
    """The section as it was before this change pass, when it had written text worth keeping."""
    if not payload.get("change_record"):
        return None
    if section.status not in ("pending", "written", "weak") or section.raw_text in ("", *FIXED_TEXTS):
        return None
    if not section.cited_source_ids:
        return None
    return section.model_copy(deep=True)


def _kept(previous: SectionState, run_id: str, update: dict, reason: str, work: Any = None) -> dict:
    """The change could not be applied to this section: its previous text stays, with a warning."""
    previous.status = "weak" if "single_source" in previous.warnings else "written"
    previous.warnings = list(dict.fromkeys([*previous.warnings, "change_not_applied"]))
    events.emit(run_id, events.WARNING, code="change_not_applied", section_id=previous.section_id,
                message=f"The change could not be applied ({reason}); the section was kept as it was")  # fmt: skip
    events.emit(run_id, events.SECTION_WRITTEN, section_id=previous.section_id, status=previous.status)
    result: dict[str, Any] = {"sections": {previous.section_id: previous.model_dump()},
                              "warnings": [*update.get("warnings", []), "change_not_applied"]}  # fmt: skip
    if work is not None:
        result.update(work.counters)
        result["sources"] = work.sources
        result["metrics"] = dict(work.metrics)
    return result


def _skipped(section: SectionState, run_id: str, update: dict, work: Any = None) -> dict:
    section.status = "skipped"
    section.raw_text = SKIPPED_TEXT
    section.content_hash = text_hash(SKIPPED_TEXT)
    section.cited_source_ids = []
    section.warnings = list(dict.fromkeys([*section.warnings, "budget_exceeded"]))
    events.emit(run_id, events.WARNING, code="budget_exceeded", message="Time or cost limit reached",
                section_id=section.section_id)  # fmt: skip
    events.emit(run_id, events.SECTION_WRITTEN, section_id=section.section_id, status="skipped")
    result: dict[str, Any] = {"sections": {section.section_id: section.model_dump()}, "warnings": ["budget_exceeded"]}
    if work is not None:
        result.update(work.counters)
        result["sources"] = work.sources
        result["metrics"] = dict(work.metrics)
    return result


def _failed(section: SectionState, run_id: str, warning: str) -> SectionState:
    section.status = "failed"
    section.raw_text = FAILED_TEXT
    section.content_hash = text_hash(FAILED_TEXT)
    section.cited_source_ids = []
    section.warnings = list(dict.fromkeys([*section.warnings, warning]))
    events.emit(run_id, events.WARNING, code=warning, message="A section could not be written",
                section_id=section.section_id)  # fmt: skip
    events.emit(run_id, events.SECTION_WRITTEN, section_id=section.section_id, status="failed")
    return section
