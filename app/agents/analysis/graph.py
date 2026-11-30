"""D7 (A6): the analysis flow, its own LangGraph graph (never a step of the research graph, so it can re-run on any
finished or edited report without searching the web again, and a failure here never blocks a report).

    START -> load -> section_sentiment (groups of sections in parallel) -> source_sentiment -> overall
          -> recommendations -> finalize -> END

    analysis = run_analysis(report)                    # an Analysis (app/agents/analysis/schema.py)
    analysis = run_analysis(report, llm=fake_model)    # tests
    analysis = run_analysis(report, info=CallInfo(max_calls=15))   # a hard cap on AI calls (scripts/analysis_smoke.py)

Every step fails soft: an exception inside a step becomes a warning plus "insufficient" results for that step, and the
flow goes on, so a run always ends with an Analysis. finalize sets report_hash (sha256 of every section's
section_id + text), report_version, model (every model that answered) and created_at.

load cuts a section longer than MAX_SECTION_CHARS (at a sentence end where possible) before any AI call, with a
warning; its word count (the weight in the overall sentiment) and its cited sources stay those of the full section.
"""

from __future__ import annotations

import logging
import operator
from datetime import UTC, datetime
from typing import Annotated, Any, TypedDict

from langchain_core.runnables import Runnable, RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from app.agents.analysis import recommendations as recommendations_step
from app.agents.analysis import sentiment
from app.agents.analysis.input import SectionView, citation_warnings, section_views
from app.agents.analysis.llm import CallInfo, model_name
from app.agents.analysis.schema import (
    OVERALL_ID,
    Analysis,
    Recommendation,
    SectionSentiment,
    SourceSentiment,
)
from app.agents.analysis.store import report_hash
from app.chatbot.kb.schema import Report

logger = logging.getLogger(__name__)

MAX_SECTION_CHARS = 6000  # about 1,000 words; real report sections are under 2,000 characters
STEP_FAILED = "The {step} step failed and was skipped; its results are marked insufficient."
RECOMMENDATIONS_FAILED = "The recommendations step failed and was skipped; no recommendations were made."

__all__ = ["MAX_SECTION_CHARS", "build_graph", "clip_view", "run_analysis"]


def _merge(left: dict[str, SectionSentiment] | None, right: dict[str, SectionSentiment] | None) -> dict:
    return {**(left or {}), **(right or {})}


class AnalysisState(TypedDict, total=False):
    report: Report
    report_version: int | None
    views: list[SectionView]
    section_results: Annotated[dict[str, SectionSentiment], _merge]  # filled by the parallel section groups
    sources: list[SourceSentiment]
    overall: SectionSentiment
    recommendations: list[Recommendation]
    warnings: Annotated[list[str], operator.add]
    analysis: Analysis


class GroupTask(TypedDict):
    group: list[SectionView]
    topic: str


def _llm(config: RunnableConfig) -> Runnable | None:
    return (config.get("configurable") or {}).get("llm")


def _info(config: RunnableConfig) -> CallInfo | None:
    return (config.get("configurable") or {}).get("info")


def clip_view(view: SectionView, limit: int = MAX_SECTION_CHARS) -> tuple[SectionView, str | None]:
    """The view with its text cut to `limit` characters (at the last sentence end before it, else a space), and a
    warning; unchanged (and no warning) when it fits."""
    if len(view.text) <= limit:
        return view, None
    cut = view.text[:limit]
    end = max(cut.rfind(". "), cut.rfind(".\n"), cut.rfind("? "), cut.rfind("! "))
    cut = cut[: end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0]
    plain_limit = min(len(view.text_plain), len(cut))
    clipped = view.model_copy(update={"text": cut, "text_plain": view.text_plain[:plain_limit]})
    warning = f"Section {view.section_id} is very long; only its first {len(cut):,} characters were analysed."
    return clipped, warning


# --- nodes ---


def load(state: AnalysisState) -> dict[str, Any]:
    report = state["report"]
    try:
        views, warnings = [], list(citation_warnings(report))
        for view in section_views(report):
            view, warning = clip_view(view)
            views.append(view)
            if warning:
                warnings.append(warning)
        return {"views": views, "warnings": warnings}
    except Exception:
        logger.exception("Analysis load step failed for report %s", report.report_id)
        return {"views": [], "warnings": [STEP_FAILED.format(step="reading")]}


def dispatch(state: AnalysisState) -> list[Send] | str:
    groups = sentiment.plan_section_groups(state.get("views") or [])
    if not groups:
        return "source_sentiment"
    topic = sentiment.report_topic(state["report"])
    return [Send("section_sentiment", GroupTask(group=group, topic=topic)) for group in groups]


def section_sentiment(task: GroupTask, config: RunnableConfig) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        results = sentiment.judge_section_group(
            task["group"], task["topic"], _llm(config), warnings=warnings, info=_info(config)
        )
    except Exception:
        logger.exception("Analysis section step failed")
        results = {v.section_id: sentiment.insufficient(v.section_id, sentiment.FAILED_REASON) for v in task["group"]}
        warnings.append(STEP_FAILED.format(step="section sentiment"))
    return {"section_results": results, "warnings": warnings}


def source_sentiment(state: AnalysisState, config: RunnableConfig) -> dict[str, Any]:
    report, views = state["report"], state.get("views") or []
    warnings: list[str] = []
    try:
        sources = sentiment.source_sentiment(
            report, views, _llm(config), section_results=_ordered(state), warnings=warnings, info=_info(config)
        )
    except Exception:
        logger.exception("Analysis source step failed for report %s", report.report_id)
        sources = [
            SourceSentiment(
                source_id=s.id,
                label="insufficient",
                justification=sentiment.SOURCE_FAILED_REASON,
                section_ids=[v.section_id for v in views if s.id in v.cited_source_ids],
            )
            for s in sorted(report.sources, key=lambda s: s.id)
        ]
        warnings.append(STEP_FAILED.format(step="source sentiment"))
    return {"sources": sources, "warnings": warnings}


def overall(state: AnalysisState, config: RunnableConfig) -> dict[str, Any]:
    warnings: list[str] = []
    try:
        result = sentiment.overall_sentiment(
            _ordered(state), state.get("views") or [], _llm(config), warnings=warnings, info=_info(config)
        )
    except Exception:
        logger.exception("Analysis overall step failed")
        result = sentiment.insufficient(OVERALL_ID, sentiment.OVERALL_FAILED_REASON)
        warnings.append(STEP_FAILED.format(step="overall sentiment"))
    return {"overall": result, "warnings": warnings}


def recommendations(state: AnalysisState, config: RunnableConfig) -> dict[str, Any]:
    try:
        items, warnings = recommendations_step.recommendations(
            state["report"], state.get("views") or [], _ordered(state), _llm(config), info=_info(config)
        )
    except Exception:
        logger.exception("Analysis recommendations step failed")
        items, warnings = [], [RECOMMENDATIONS_FAILED]
    return {"recommendations": items, "warnings": warnings}


def finalize(state: AnalysisState, config: RunnableConfig) -> dict[str, Any]:
    report = state["report"]
    info = _info(config)
    models = ", ".join(info.models) if info is not None and info.models else ""
    analysis = Analysis(
        report_id=report.report_id,
        report_version=state.get("report_version"),
        report_hash=report_hash(report),
        overall=state.get("overall") or sentiment.insufficient(OVERALL_ID, sentiment.OVERALL_FAILED_REASON),
        sections=_ordered(state),
        sources=state.get("sources") or [],
        recommendations=state.get("recommendations") or [],
        warnings=list(dict.fromkeys(state.get("warnings") or [])),
        model=models or model_name(_llm(config)),
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    return {"analysis": analysis}


def _ordered(state: AnalysisState) -> list[SectionSentiment]:
    """The section results in section order; a section with no result (its step crashed) is insufficient."""
    results = state.get("section_results") or {}
    return [
        results.get(v.section_id) or sentiment.insufficient(v.section_id, sentiment.FAILED_REASON)
        for v in state.get("views") or []
    ]


# --- the graph ---


def build_graph() -> Any:
    builder = StateGraph(AnalysisState)
    builder.add_node("load", load)
    builder.add_node("section_sentiment", section_sentiment)
    builder.add_node("source_sentiment", source_sentiment)
    builder.add_node("overall", overall)
    builder.add_node("recommendations", recommendations)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "load")
    builder.add_conditional_edges("load", dispatch, ["section_sentiment", "source_sentiment"])
    builder.add_edge("section_sentiment", "source_sentiment")
    builder.add_edge("source_sentiment", "overall")
    builder.add_edge("overall", "recommendations")
    builder.add_edge("recommendations", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile()


_GRAPH = None


def run_analysis(
    report: Report,
    *,
    llm: Runnable | None = None,
    report_version: int | None = None,
    info: CallInfo | None = None,
) -> Analysis:
    """Analyse `report` (a validated Report) and return the Analysis. Never raises for a failing step."""
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    info = info if info is not None else CallInfo()
    config: RunnableConfig = {
        "configurable": {"llm": llm, "info": info},
        "run_name": "analysis",
        "tags": ["analysis"],
        "metadata": {"report_id": report.report_id},
    }
    state = _GRAPH.invoke({"report": report, "report_version": report_version, "warnings": []}, config=config)
    return state["analysis"]
