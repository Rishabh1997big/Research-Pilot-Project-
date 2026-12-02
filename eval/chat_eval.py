"""Ask a report's questions through the real report chat, in a temporary knowledge base (shared by E6 and E7).

    prepare_env()                                   # BEFORE app.chatbot is imported: temporary data folder etc.
    components = make_components(llm)               # the chat's search stack with this model
    outcomes, summary = ask_report(report, topic_questions(qa_items, "t01"), components)

The same setup as scripts/eval_report_chat.py: the real embedding model, hybrid search and reranker, the router and
guardrail on, everything in a temporary folder (never data/chatbot). The questions go through eval/chatbot_runner.py,
so each Outcome keeps the answer and the excerpts the AI saw.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable
from typing import Any


def prepare_env() -> str:
    """Point the chat at a fresh temporary data folder and switch tracing off. Call before importing app.chatbot."""
    folder = os.environ.get("EVAL_CHATBOT_DATA_DIR") or tempfile.mkdtemp(prefix="researchpilot-eval-")
    os.environ["EVAL_CHATBOT_DATA_DIR"] = folder
    os.environ["CHATBOT_DATA_DIR"] = folder
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ.setdefault("GRAPH_ROUTER", "true")  # the fixed "not in the report" reply needs the router
    os.environ.setdefault("GUARDRAIL", "warn")
    return folder


def topic_questions(items: Iterable[Any], topic_id: str) -> list[Any]:
    """The qa_set.json questions of one topic as chatbot_runner Questions (answerable / must_refuse)."""
    from eval.chatbot_runner import Question

    return [
        Question(
            id=q.id,
            type="answerable" if q.answerable else "must_refuse",
            question=q.question,
            expected_sections=tuple(q.expected_sections),
            must_refuse=not q.answerable,
        )
        for q in items
        if q.topic_id == topic_id
    ]


def make_components(llm: Any, claim_check: str = "off") -> Any:
    """The chat's shared components with a chat engine on `llm` (as scripts/eval_report_chat.py builds it)."""
    from app.chatbot import deps
    from app.chatbot.chat.engine import LangGraphEngine
    from app.chatbot.config import get_settings

    components = deps.shared_components()
    if components.retriever is None or components.store is None or components.embedder is None:
        raise RuntimeError(f"The chat's search stack is not available: {components.missing}")
    settings = get_settings()
    components.engine = LangGraphEngine(
        llm, components.retriever, [], router=settings.graph_router, guardrail=settings.guardrail,
        claim_check=claim_check,
    )  # fmt: skip
    return components


def ask_report(report: dict[str, Any], questions: list[Any], components: Any) -> tuple[list[Any], dict[str, Any]]:
    """Ingest the report into the temporary knowledge base and ask the questions: (outcomes, summary)."""
    from app.chatbot.kb.ingest import ingest_report
    from app.chatbot.kb.schema import parse_report
    from eval.chatbot_runner import Outcome, run_report

    report_id = report["report_id"]
    ingest_report(parse_report(report), embedder=components.embedder, store=components.store)
    chunks = {c.id: c.text for c in components.store.all_chunks({"report_id": report_id})}
    result = run_report(report_id, questions, components, chunks)
    return [Outcome(**o) for o in result["outcomes"]], result["summary"]
