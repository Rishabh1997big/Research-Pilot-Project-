"""Entry points for evaluation and integration (RAGBOT_TASKS.md T15 step 1).

    answer_question(question, report_id)  ask the report chatbot one question, exactly as a report chat would
    retrieve_only(question, report_id)    only the search step (for retrieval metrics: context precision / recall)

Both use the app's shared components (built once, lazily, from `.env`; see deps.shared_components) unless
`components` is given, which is how tests
and the evaluation harness inject fakes. A question goes through the same input checks as a real chat (report-mode
guardrails, email redaction), so evaluation measures what users actually get.
"""

from __future__ import annotations

import uuid

from app.chatbot.deps import Components, shared_components
from app.chatbot.kb.schema import ID_PATTERN
from app.chatbot.models import EngineResult, Message, RetrievedChunk
from app.chatbot.services import prepare_message


def _default_components() -> Components:
    """The process-wide components (the same ones the chat endpoints and the research delivery use)."""
    return shared_components()


def _check_report_id(report_id: str) -> None:
    if not isinstance(report_id, str) or not ID_PATTERN.match(report_id):
        raise ValueError(f"Not a valid report id: {report_id!r}")


def answer_question(
    question: str,
    report_id: str,
    *,
    history: list[Message] | None = None,
    components: Components | None = None,
    session_id: str | None = None,
) -> EngineResult:
    """Answer `question` about one report. A blocked question returns the fixed block reply and no sources.

    Each call gets its own session id unless one is given, so conversation memory never leaks between test questions.
    """
    _check_report_id(report_id)
    blocked, text = prepare_message(question, report_id)
    if blocked:
        return EngineResult(answer=blocked, sources=[])
    comps = components or _default_components()
    return comps.engine.invoke(
        message=text,
        history=history or [],
        session_id=session_id or f"eval-{uuid.uuid4().hex[:12]}",
        report_id=report_id,
    )


def retrieve_only(
    question: str, report_id: str, k: int | None = None, *, components: Components | None = None
) -> list[RetrievedChunk]:
    """The chunks the search step returns for `question`, from this report only (no model call)."""
    _check_report_id(report_id)
    comps = components or _default_components()
    if comps.retriever is None:
        raise RuntimeError("Search is not available: " + "; ".join(f"{k}: {v}" for k, v in comps.missing.items()))
    return comps.retriever.retrieve(question, k=k, filters={"report_id": report_id})
