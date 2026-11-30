"""The hand-off between the research agent and the chatbot, in the same process.

The research agent finishes a report and calls `deliver_to_kb` (app/agents/research/export.py). With
RA_KB_MODE=inprocess that function calls `ingest_research_report` below, which validates the report with the chatbot's
contract checks and saves it into the chatbot's knowledge base and report registry, using the process-wide components
(the same ones the chat endpoints use). The whole report is delivered every time (first completion, and after
every change request).

`RA_KB_MODE=http` does the same over HTTP instead (PUT /api/reports/{id}, see api/reports.py).
"""

from __future__ import annotations

import logging
from typing import Any

from app.chatbot.config import get_settings
from app.chatbot.deps import Components, shared_components
from app.chatbot.kb.ingest import IngestResult, ingest_report
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.kb.schema import ReportValidationError, parse_report

logger = logging.getLogger(__name__)

_registry: ReportRegistry | None = None


def shared_registry() -> ReportRegistry:
    """The report registry of the running process (one instance, so its write lock covers every writer)."""
    global _registry
    if _registry is None:
        settings = get_settings()
        settings.ensure_dirs()
        _registry = ReportRegistry(settings.reports_path)
    return _registry


def ingest_research_report(report: Any, *, components: Components | None = None) -> IngestResult:
    """Save one finished research report. `report` is the exported JSON as a dict or a pydantic model.

    Raises ReportValidationError if it breaks the chatbot's contract, and RuntimeError if the knowledge base cannot
    index right now (for example the embedding model is missing); the caller records that as a delivery warning, never
    as a failed research run."""
    data = report.model_dump() if hasattr(report, "model_dump") else report
    parsed = parse_report(data)
    comps = components or shared_components()
    if not comps.can_index or comps.embedder is None or comps.store is None:
        missing = ", ".join(f"{k}: {v}" for k, v in comps.missing.items()) or "unknown reason"
        raise RuntimeError(f"The knowledge base cannot index right now ({missing})")
    registry = shared_registry() if components is None else None
    result = ingest_report(parsed, embedder=comps.embedder, store=comps.store, registry=registry)
    logger.info("Report %s saved to the knowledge base: %d chunks", result.report_id, result.chunks)
    return result


__all__ = ["ReportValidationError", "ingest_research_report", "shared_registry"]
