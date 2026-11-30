"""Guardrails: an answer is checked against the passages it was written from, and a bad one is flagged or replaced."""

from __future__ import annotations

from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.chatbot.chat import guardrails
from app.chatbot.chat.engine import LangGraphEngine, get_engine
from app.chatbot.chat.guardrails import check, warn_text
from app.chatbot.chat.routing import NOT_FOUND_ANSWER
from app.chatbot.config import load_settings
from app.chatbot.models import Message
from app.chatbot.tools import get_tools
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel, StaticRetriever, make_chunk

LEAVE = "[leave_policy.md] Full-time employees receive 24 days of paid annual leave per calendar year."
PASSAGES = [
    LEAVE,
    "[leave_policy.md] Employees who join part-way through the year receive annual leave pro rata from their start "
    "date.",
    "[expense_policy.md] Hotel stays are reimbursed up to 260 USD per night in New York and 180 USD in other cities.",
]


# ---- the check itself ------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "Full-time employees receive 24 days of paid annual leave per calendar year.",
        "Hotels are reimbursed up to 260 USD per night in New York.",
        "You get 24 days, and the hotel limit is 260 USD in New York or 180 USD elsewhere.",
        "I do not know.",  # no numbers and too short to judge
    ],
)
def test_answers_the_documents_support_pass(answer: str) -> None:
    assert check(answer, PASSAGES + ["How many days of leave and what is the hotel limit?"]).ok


@pytest.mark.parametrize("wrong", ["30", "14", "45", "2.5", "9"])
def test_an_invented_number_is_caught_and_named(wrong: str) -> None:
    verdict = check(f"Full-time employees receive {wrong} days of paid annual leave.", PASSAGES)
    assert not verdict.ok and verdict.numbers == [wrong]


def test_numbers_are_compared_as_numbers_not_as_text() -> None:
    assert check("The budget is 1500 USD.", ["The annual learning budget is 1,500 USD."]).ok  # 1,500 is 1500
    assert not check("The budget is 15000 USD.", ["The annual learning budget is 1,500 USD."]).ok
    assert check("It is 99.95 percent.", ["Availability is 99.95 percent."]).ok
    assert not check("It is 99.5 percent.", ["Availability is 99.95 percent."]).ok  # 99.5 is not 99.95


def test_numbers_from_the_question_and_the_conversation_are_allowed() -> None:
    material = [*PASSAGES, "I have 10 days of leave left. How many remain if I take 5?"]
    assert check("You would have 5 days left.", material).ok  # 5 is in the question
    assert check("Taking 5 of your 10 days leaves 5.", material).ok


def test_list_numbering_is_not_a_fact() -> None:
    answer = "1. Submit the form.\n2. Wait for approval.\n3. Book the flight."
    assert check(answer, ["Submit the form, wait for approval, then book the flight."]).ok


def test_a_calculated_total_is_accepted_only_when_its_working_is_shown() -> None:
    material = ["The learning budget is 1500 USD.", "The monitor allowance is 250 USD."]
    assert check("The budget is 1500 USD and the monitor allowance is 250 USD, a total of 1750 USD.", material).ok
    assert check("250 USD plus 1500 USD is 1750 USD.", material).ok
    assert check("About 15% of 1500 USD is 225 USD, and the allowance is 250 USD.", material + ["15 percent"]).ok
    assert not check(
        "The total is 1750 USD.", material
    ).ok  # a bare total shows no working: indistinguishable from invented
    assert not check(
        "The budget is 1500 USD and the allowance is 250 USD, a total of 1800 USD.", material
    ).ok  # wrong sum


def test_a_made_up_answer_is_caught_even_without_numbers() -> None:
    made_up = (
        "The company provides a generous relocation package including temporary housing, language classes and a "
        "dedicated concierge who coordinates every detail of the move for the entire family."
    )
    verdict = check(made_up, PASSAGES)
    assert not verdict.ok and verdict.numbers == []


def test_one_invented_sentence_cannot_hide_in_a_long_correct_answer() -> None:
    answer = (
        "Full-time employees receive 24 days of paid annual leave per calendar year. "
        "Employees who join part-way through the year receive annual leave pro rata from their start date. "
        "The employee must also submit form seven to the regional director and wait for a written confirmation letter "
        "before any payment is released by the finance committee."
    )
    verdict = check(answer, PASSAGES)
    assert not verdict.ok and verdict.sentences and "form seven" in verdict.sentences[0]


def test_a_paraphrase_is_not_punished() -> None:
    answer = (
        "Staff who work full time are entitled to 24 days of paid annual leave every calendar year, and anyone who "
        "starts during the year gets a proportional amount calculated from their start date."
    )
    assert check(answer, PASSAGES).ok


def test_the_warning_names_what_could_not_be_found() -> None:
    assert "the number 30" in warn_text(check("You get 30 days.", PASSAGES))
    assert "the numbers 30, 31" in warn_text(guardrails.Verdict(False, numbers=["30", "31"]))
    assert "check this answer" in warn_text(guardrails.Verdict(False))


# ---- the engine ------------------------------------------------------------


class Says(FakeChatModel):
    """Answers with exactly `reply` (and can use its tool when asked)."""


def _engine(reply: str, mode: str, chunks: list[str] | None = None, **extra: Any) -> tuple[LangGraphEngine, Says]:
    llm = Says(reply=reply, **extra.pop("llm_args", {}))
    retriever = StaticRetriever([make_chunk(t, source="leave_policy.md") for t in (chunks or [LEAVE])])
    return LangGraphEngine(llm, retriever, extra.pop("tools", []), guardrail=mode, **extra), llm


GOOD, BAD = "You get 24 days of paid annual leave.", "You get 30 days of paid annual leave."


def test_off_is_the_classic_engine_and_changes_nothing() -> None:
    engine, _ = _engine(BAD, "off")
    assert "guardrail" not in engine.graph.get_graph().nodes and not engine.guardrail_enabled
    assert engine.invoke("How many days?", [], "s").answer == BAD  # even a wrong answer is passed through when off


def test_an_unknown_mode_is_treated_as_off() -> None:
    assert not _engine(BAD, "strict")[0].guardrail_enabled


def test_get_engine_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUARDRAIL", "block")
    assert not get_engine(llm=FakeChatModel(), retriever=None, tools=[]).guardrail_enabled  # type: ignore[attr-defined]
    assert load_settings().guardrail == "block"  # the setting is read, but only app/deps.py hands it to the engine


@pytest.mark.parametrize("mode", ["warn", "block"])
def test_a_supported_answer_is_never_touched(mode: str) -> None:
    engine, _ = _engine(GOOD, mode)
    result = engine.invoke("How many days of leave?", [], "s")
    assert result.answer == GOOD and [s.source for s in result.sources] == ["leave_policy.md"]


def test_warn_keeps_the_answer_adds_a_note_and_keeps_the_sources() -> None:
    result = _engine(BAD, "warn")[0].invoke("How many days of leave?", [], "s")
    assert result.answer.startswith(BAD) and "I could not find the number 30 in the documents" in result.answer
    assert [s.source for s in result.sources] == ["leave_policy.md"]


def test_block_replaces_the_answer_and_removes_the_misleading_sources() -> None:
    result = _engine(BAD, "block")[0].invoke("How many days of leave?", [], "s")
    assert result.answer == NOT_FOUND_ANSWER and result.sources == []


def test_an_answer_without_document_passages_is_not_checked() -> None:
    llm = Says(reply="Hello! I can see 30 things.")
    engine = LangGraphEngine(llm, StaticRetriever([]), [], guardrail="block")  # nothing was retrieved
    assert engine.invoke("hello", [], "s").answer == "Hello! I can see 30 things."


def test_a_tool_answer_is_not_checked_because_the_tool_made_its_numbers() -> None:
    engine, _ = _engine(
        "The product is 42.",
        "block",
        tools=get_tools(),
        llm_args={"tool_name": "calculator", "tool_args": {"expression": "6 * 7"}},
    )
    result = engine.invoke(f"{TOOL_TRIGGER} what is 6 * 7?", [], "s")
    assert "42" in result.answer and result.answer != NOT_FOUND_ANSWER


def test_numbers_from_the_conversation_memory_and_earlier_answers_count_as_supported() -> None:
    engine, _ = _engine("Your 30 day notice period is stated.", "block")
    history = [
        Message(role="user", content="My notice period is 30 days."),
        Message(role="assistant", content="Noted."),
    ]
    assert engine.invoke("What is my notice period?", history, "s").answer != NOT_FOUND_ANSWER


def test_a_problem_inside_the_check_lets_the_answer_through(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("bug in the check")

    monkeypatch.setattr(guardrails, "check", boom)
    assert _engine(BAD, "block")[0].invoke("How many days?", [], "s").answer == BAD


def test_the_guardrail_runs_after_a_tool_loop_and_after_an_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, _ = _engine(
        "You get 30 days.", "block", tools=get_tools(), tool_approval=("calculator",), checkpointer=MemorySaver(),
        llm_args={"tool_name": "calculator", "tool_args": {"expression": "6 * 7"}},
    )  # fmt: skip
    assert "guardrail" in engine.graph.get_graph().nodes
    pending = engine.invoke(f"{TOOL_TRIGGER} what is 6 * 7?", [], "s").pending
    assert pending is not None  # the approval step still works with the guardrail switched on
    assert "42" in engine.resume(pending.approval_id, True, "s").answer


def test_routing_memory_and_checkpoints_work_with_the_guardrail() -> None:
    from app.chatbot.chat.memory import in_memory_store

    engine, _ = _engine(
        BAD, "block", router=True, store=in_memory_store(), memory_summary=True, checkpointer=MemorySaver()
    )
    assert engine.invoke("How many days of leave do I get?", [], "chat-1").answer == NOT_FOUND_ANSWER
    assert engine.invoke("hello", [], "chat-1").answer == BAD  # small talk is not a document answer: not checked


def test_the_graph_without_the_guardrail_is_exactly_the_classic_one() -> None:
    def shape(engine: LangGraphEngine) -> tuple[Any, Any]:
        graph = engine.graph.get_graph()
        return sorted(graph.nodes), sorted((e.source, e.target, bool(e.conditional)) for e in graph.edges)

    off = shape(_engine(GOOD, "off", tools=get_tools())[0])
    on = shape(_engine(GOOD, "warn", tools=get_tools())[0])
    assert off[0] == ["__end__", "__start__", "generate", "retrieve", "tools"]
    assert (
        "guardrail" in on[0] and ("guardrail", "__end__", False) in on[1] and ("generate", "guardrail", True) in on[1]
    )


# ---- streaming ------------------------------------------------------------


def _text(events: list[dict[str, Any]]) -> str:
    """What a browser would end up showing: tokens added up, cleared by a reset."""
    shown = ""
    for event in events:
        if event["type"] == "reset":
            shown = ""
        elif event["type"] == "token":
            shown += event["text"]
    return shown


def test_streaming_shows_the_warning_note_after_the_answer() -> None:
    events = list(_engine(BAD, "warn")[0].stream("How many days?", [], "s"))
    assert _text(events) == events[-1]["result"].answer and "I could not find the number 30" in _text(events)
    assert [e["type"] for e in events].count("reset") == 0  # the note is added to the text, nothing is cleared


def test_streaming_replaces_a_blocked_answer() -> None:
    events = list(_engine(BAD, "block")[0].stream("How many days?", [], "s"))
    assert _text(events) == NOT_FOUND_ANSWER and "reset" in [e["type"] for e in events]


def test_streaming_a_supported_answer_is_unchanged_and_not_sent_twice() -> None:
    events = list(_engine(GOOD, "block")[0].stream("How many days?", [], "s"))
    assert _text(events) == GOOD and [e["type"] for e in events].count("reset") == 0
