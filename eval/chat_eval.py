"""E6/E7: ask a report's questions through the real report chat, as a user would, for the chat metrics.

    os.environ["CHATBOT_DATA_DIR"] = tempfile.mkdtemp()      # BEFORE importing this module: never data/chatbot
    components = chat_components(llm)                         # the real search stack, with `llm` answering
    outcomes = ask_report(report, questions, components)      # chatbot_runner Outcome records, as dicts
    questions, references = topic_questions("t01")            # the qa_set questions of a topic (E2)

The chat is the real one (app/chatbot: input checks, router, hybrid search, reranker, engine); only the model is
chosen by the caller: the real one behind a call cap, or eval.chatbot_runner.ExtractiveFakeLLM (free, no key).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from eval.chatbot_runner import Question, run_question
from eval.datasets import load_qa_set

__all__ = ["ask_report", "chat_components", "fixture_references", "topic_questions"]


def chat_components(llm: Any) -> Any:
    from app.chatbot import deps
    from app.chatbot.chat.engine import LangGraphEngine
    from app.chatbot.config import get_settings

    components = deps.shared_components()
    if components.retriever is None or components.store is None or components.embedder is None:
        raise RuntimeError(f"The chat's search stack is not available: {components.missing}")
    settings = get_settings()
    components.engine = LangGraphEngine(
        llm, components.retriever, [], router=settings.graph_router, guardrail=settings.guardrail, claim_check="off"
    )
    return components


def ask_report(report: dict[str, Any], questions: list[Question], components: Any) -> list[dict[str, Any]]:
    from app.chatbot.kb.ingest import ingest_report
    from app.chatbot.kb.schema import parse_report

    report_id = report["report_id"]
    ingest_report(parse_report(report), embedder=components.embedder, store=components.store)
    chunks = {c.id: c.text for c in components.store.all_chunks({"report_id": report_id})}
    return [asdict(run_question(q, report_id, components, chunks)) for q in questions]


def topic_questions(topic_id: str) -> tuple[list[Question], dict[str, str | None]]:
    """The qa_set questions of one topic as chat questions, and the expected answer of each answerable one."""
    questions, references = [], {}
    for item in load_qa_set():
        if item.topic_id != topic_id:
            continue
        questions.append(
            Question(id=item.id, type="answerable" if item.answerable else "must_refuse", question=item.question,
                     expected_sections=tuple(item.expected_sections), must_refuse=not item.answerable)
        )  # fmt: skip
        references[item.id] = item.expected_answer if item.answerable else None
    return questions, references


def fixture_references(questions: list[Question]) -> dict[str, str | None]:
    """For the fixture question files (eval/fixtures/questions): the expected facts, joined, as the reference."""
    return {q.id: "; ".join(q.expected_facts) if q.expected_facts else None for q in questions}
