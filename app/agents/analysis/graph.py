"""D7 (A6): the analysis agent's own LangGraph flow.

    analysis = run_analysis(report_json)                     # an Analysis (schema.py); never raises for AI trouble
    analysis = run_analysis(report, llm=fake, ctx=ctx)       # tests: a fake model; ctx counts the AI calls

    START -> load -> section (one per section, in parallel) -> sources -> overall -> recommendations -> finalize -> END

A separate graph, not a step of the research graph: it runs again on any finished or edited report without searching
the web, it is tested alone, and a failure here never touches a report. Every step fails soft (rule R5): an error in
a step gives that step's "not judged" result and a warning, and the next steps still run. finalize sets report_hash
(see `report_hash`), report_version, the model that really answered, created_at, and the warnings.
"""

from __future__ import annotations

import hashlib
import logging
import operator
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import Runnable
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.input import SectionView, citation_warnings, load_report, section_views
from app.agents.analysis.llm import model_name
from app.agents.analysis.recommendations import recommendations
from app.agents.analysis.schema import Analysis, Recommendation, SectionSentiment, SourceSentiment
from app.agents.analysis.sentiment import (
    insufficient,
    overall_sentiment,
    section_sentiment,
    source_sentiment,
)
from app.chatbot.kb.schema import Report

logger = logging.getLogger(__name__)

MAX_PARALLEL_SECTIONS = 4  # sections judged at the same time (the free tiers are paced as well)
STEP_FAILED = "The {step} step failed, so that part of the analysis is missing."

__all__ = ["build_graph", "report_hash", "run_analysis"]


class AnalysisState(TypedDict, total=False):
    report: Report
    views: list[SectionView]
    section_results: Annotated[list[SectionSentiment], operator.add]  # one per section, from the parallel steps
    sources: list[SourceSentiment]
    overall: SectionSentiment
    recommendations: list[Recommendation]
    analysis: Analysis


class SectionTask(TypedDict):
    view: SectionView
    topic: str


def report_hash(report: Report) -> str:
    """sha256 of every section's section_id + text, in report order. A saved analysis whose hash differs from the
    report's current one is stale. (The same rule as the example in docs/ANALYSIS.md.)"""
    sections = sorted(report.sections, key=lambda s: s.index)
    return hashlib.sha256("".join(s.section_id + s.text for s in sections).encode("utf-8")).hexdigest()


def run_analysis(
    report: Mapping[str, Any] | Report,
    *,
    llm: Runnable | None = None,
    report_version: int | None = None,
    ctx: AnalysisContext | None = None,
) -> Analysis:
    """Analyse one report. Raises ReportValidationError only when the report itself breaks the format."""
    parsed = load_report(report)
    if report_version is None and isinstance(report, Mapping):
        report_version = _version(report.get("version"))
    ctx = ctx or AnalysisContext(llm=llm)
    graph = build_graph(ctx, report_version)
    state = graph.invoke({"report": parsed}, config={"max_concurrency": MAX_PARALLEL_SECTIONS})
    return state["analysis"]


def build_graph(ctx: AnalysisContext, report_version: int | None = None):
    """The compiled flow for one run; `ctx` carries the model, the counters and the warnings."""

    def load(state: AnalysisState) -> dict[str, Any]:
        report = state["report"]
        for warning in citation_warnings(report):
            ctx.warn(warning)
        return {"views": section_views(report)}

    def fan_out(state: AnalysisState) -> list[Send] | str:
        tasks = [Send("section", SectionTask(view=v, topic=state["report"].topic)) for v in state["views"]]
        return tasks or "sources"

    def section(task: SectionTask) -> dict[str, Any]:
        view = task["view"]
        try:
            result = section_sentiment(view, task["topic"], ctx)
        except Exception:
            logger.exception("Analysis: section %s failed", view.section_id)
            ctx.warn(f"Section {view.section_id} could not be judged because of an error.")
            result = insufficient(view.section_id, "This section could not be judged.")
        return {"section_results": [result]}

    def sources(state: AnalysisState) -> dict[str, Any]:
        results = _in_order(state)
        found = _safe("source", lambda: source_sentiment(state["report"], state["views"], results, ctx), [])
        return {"sources": found}

    def overall(state: AnalysisState) -> dict[str, Any]:
        topic = state["report"].topic
        result = _safe(
            "overall sentiment",
            lambda: overall_sentiment(_in_order(state), state["views"], ctx, topic=topic),
            None,
        )
        return {"overall": result or insufficient("overall", "The overall sentiment could not be judged.")}

    def recommend(state: AnalysisState) -> dict[str, Any]:
        items = _safe(
            "recommendations",
            lambda: recommendations(state["report"], state["views"], _in_order(state), ctx),
            [],
        )
        return {"recommendations": items}

    def finalize(state: AnalysisState) -> dict[str, Any]:
        report = state["report"]
        analysis = Analysis(
            report_id=report.report_id,
            report_version=report_version,
            report_hash=report_hash(report),
            overall=state["overall"],
            sections=_in_order(state),
            sources=state.get("sources", []),
            recommendations=state.get("recommendations", []),
            warnings=list(ctx.warnings),
            model=ctx.info.model or model_name(ctx.llm),
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
        return {"analysis": analysis}

    def _safe(step: str, fn, fallback):
        try:
            return fn()
        except Exception:
            logger.exception("Analysis: the %s step failed", step)
            ctx.warn(STEP_FAILED.format(step=step))
            return fallback

    builder = StateGraph(AnalysisState)
    builder.add_node("load", load)
    builder.add_node("section", section)
    builder.add_node("sources", sources)
    builder.add_node("overall", overall)
    builder.add_node("recommendations", recommend)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "load")
    builder.add_conditional_edges("load", fan_out, ["section", "sources"])
    builder.add_edge("section", "sources")
    builder.add_edge("sources", "overall")
    builder.add_edge("overall", "recommendations")
    builder.add_edge("recommendations", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile()


def _in_order(state: AnalysisState) -> list[SectionSentiment]:
    """The section results in report order (parallel steps finish in any order)."""
    order = {v.section_id: n for n, v in enumerate(state.get("views", []))}
    return sorted(state.get("section_results", []), key=lambda r: order.get(r.section_id, len(order)))


def _version(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
