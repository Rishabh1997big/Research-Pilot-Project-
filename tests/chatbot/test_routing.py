"""Routing: small talk and sums skip the search, and a question the documents cannot answer gets a fixed reply."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import eval_answers
import pytest
from compare_chunking import QUESTIONS
from compare_retrieval import KEYWORD_STYLE
from compare_samples import NEW_QUESTIONS
from langgraph.checkpoint.memory import MemorySaver

from app.chatbot.chat import routing
from app.chatbot.chat.engine import LangGraphEngine, get_engine
from app.chatbot.chat.memory import in_memory_store
from app.chatbot.chat.routing import CHAT, DOCS, FOLLOWUP, NOT_FOUND_ANSWER, classify
from app.chatbot.config import get_settings
from app.chatbot.models import Message, RetrievedChunk
from app.chatbot.tools import get_tools
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel, StaticRetriever, make_chunk

CHUNK = make_chunk("Annual leave is 24 days.", source="leave.md")


class SpyRetriever:
    """Returns what it is given and counts how often it is asked."""

    def __init__(self, hits: list[RetrievedChunk]) -> None:
        self.hits, self.asked = hits, 0

    def retrieve(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        self.asked += 1
        return self.hits


def _found() -> SpyRetriever:
    return SpyRetriever(StaticRetriever([CHUNK]).retrieve("x"))


def _engine(retriever: Any, llm: FakeChatModel | None = None, *, router: bool = True, **extra: Any) -> LangGraphEngine:
    return LangGraphEngine(llm or FakeChatModel(reply="ok"), retriever, extra.pop("tools", []), router=router, **extra)


# ---- the classifier ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    ["hello", "Hi there!", "thanks!", "thank you so much", "ok great", "ok, thanks", "goodbye", "who are you?",
     "what can you do?", "how are you today?", "what is 25 * 4?", "25*4", "100 / 4", "calculate 12 + 30",
     "what is 15% of 240?", "what's the square root of 144", "what time is it?", "what's the date today?",
     "what day is it", "tell me the time", "how many days until Christmas?", "My name is Priya",
     "I work in the Platform team", "I prefer short answers"],
)  # fmt: skip
def test_these_messages_skip_the_document_search(message: str) -> None:
    assert classify(message, has_history=False) == CHAT


@pytest.mark.parametrize(
    "message",
    [
        "What is the dress code on Mars?", "What is the capital of France?", "tell me a joke",
        "write me a poem about the sea", "Translate good morning to Spanish", "How do I bake a chocolate cake?",
        "Who won the world cup in 2018?", "What time does the VPN disconnect?", "How many days is the notice period?",
        "What date is the deadline for expense claims?", "Hello, how many days of leave do I get?",
        "thanks, and what is the on-call allowance?", "On what date do we celebrate Founders Day?",
        "How long after a breach must a vendor notify us?", "What day are deploys allowed?",
        "What is 5 days of leave worth?",
    ],
)  # fmt: skip
def test_these_messages_search_the_documents(message: str) -> None:
    assert classify(message, has_history=False) == DOCS


@pytest.mark.parametrize(
    ("message", "route"),
    [("What is my name?", FOLLOWUP), ("and what about carry-over?", FOLLOWUP), ("why is that?", FOLLOWUP),
     ("Can you explain that?", FOLLOWUP), ("What did I ask earlier?", FOLLOWUP), ("tell me more", FOLLOWUP),
     ("What is the dress code on Mars?", DOCS), ("How many days of leave do I get?", DOCS),
     ("what is 25 * 4?", CHAT), ("thanks!", CHAT)],
)  # fmt: skip
def test_routes_when_the_chat_already_has_earlier_messages(message: str, route: str) -> None:
    assert classify(message, has_history=True) == route


@pytest.mark.parametrize(
    "message",
    ["yo what's up", "thx mate", "lol", "good job", "hmm ok", "nice one", "sup", "alright then", "wow",
     "what's 15 plus 27", "what is 25 minus 7", "hi, how's it going?", "have a good one", "hey, are you there?",
     "thanks a lot, that helps", "see you later", "great work", "take care"],
)  # fmt: skip
def test_casual_messages_skip_the_document_search(message: str) -> None:
    assert classify(message, has_history=False) == CHAT


@pytest.mark.parametrize(
    "message",
    ["pls tell me the notice period", "ok so how many vacation days do i get", "please explain the expense rules",
     "I want to know how many days of leave I get", "tell me about the hotel limit", "how many times can I take leave"],
)  # fmt: skip
def test_a_request_that_mentions_me_or_i_is_still_searched(message: str) -> None:
    """A real request must never be mistaken for a statement about the speaker ("tell ME ...", "... do I get")."""
    assert classify(message, has_history=False) != CHAT


@pytest.mark.parametrize(
    "message",
    [
        "My name is Priya",
        "I work in the Platform team",
        "I prefer short answers",
        "hi, my name is Priya",
        "Hello! I work in the Platform team",
        "hey I prefer short answers",
    ],
)
def test_a_plain_statement_about_the_speaker_is_still_chat(message: str) -> None:
    assert classify(message, has_history=False) == CHAT


@pytest.mark.parametrize("has_history", [False, True])
def test_bare_terms_and_codes_are_searched_not_treated_as_small_talk(has_history: bool) -> None:
    """A search for a code or a name ("extension 4410", "SOC 2 Type II") has no question word but is searched."""
    lost = [(q, classify(q, has_history)) for q, _, _ in KEYWORD_STYLE if classify(q, has_history) == CHAT]
    assert lost == []


@pytest.mark.parametrize("message", ["The sky is blue", "extension 4410", "Retry-After header", "quarterly bonus"])
def test_a_statement_about_something_else_is_searched_but_never_gets_the_not_found_reply(message: str) -> None:
    assert classify(message, has_history=False) == FOLLOWUP
    engine = _engine(SpyRetriever([]))
    assert engine.invoke(message, [], "s1").answer == "ok"  # nothing found: the AI answers, no fixed reply


def test_a_bare_term_that_matches_a_document_is_answered_from_it() -> None:
    retriever = _found()
    result = _engine(retriever).invoke("extension 4410", [], "s1")
    assert retriever.asked == 1 and [s.source for s in result.sources] == [CHUNK.source]


def test_a_follow_up_with_no_earlier_messages_is_just_a_question() -> None:
    assert classify("why is that?", has_history=False) == DOCS  # nothing to refer back to


def test_no_real_document_question_is_ever_sorted_away_from_the_documents() -> None:
    """The most important safety check: every question we know the documents can answer must still be searched."""
    questions = [q for q, _, _ in QUESTIONS + NEW_QUESTIONS] + [
        q for q, _ in eval_answers.REWORDED + eval_answers.KNOWN
    ]
    assert len(questions) > 100
    lost = [(q, classify(q, False)) for q in questions if classify(q, False) != DOCS]
    assert lost == []


# ---- the classic graph is untouched when routing is off ------------------------------------------


def _shape(engine: LangGraphEngine) -> tuple[list[str], list[tuple[str, str, bool]]]:
    graph = engine.graph.get_graph()
    return sorted(graph.nodes), sorted((e.source, e.target, bool(e.conditional)) for e in graph.edges)


def test_with_routing_off_the_graph_is_exactly_the_classic_one() -> None:
    """These shapes were captured from the code BEFORE routing existed (extracted from the backup)."""
    tools_edges = [("generate", "__end__", True), ("generate", "tools", True), ("tools", "generate", False)]
    expected = {
        "retriever+tools": (
            ["__end__", "__start__", "generate", "retrieve", "tools"],
            sorted([("__start__", "retrieve", False), ("retrieve", "generate", False), *tools_edges]),
        ),
        "retriever only": (
            ["__end__", "__start__", "generate", "retrieve"],
            sorted([("__start__", "retrieve", False), ("generate", "__end__", False), ("retrieve", "generate", False)]),
        ),
        "no retriever, tools": (
            ["__end__", "__start__", "generate", "tools"],
            sorted([("__start__", "generate", False), *tools_edges]),
        ),
        "plain": (
            ["__end__", "__start__", "generate"],
            sorted([("__start__", "generate", False), ("generate", "__end__", False)]),
        ),
    }
    built = {
        "retriever+tools": _engine(_found(), router=False, tools=get_tools()),
        "retriever only": _engine(_found(), router=False),
        "no retriever, tools": _engine(None, router=False, tools=get_tools()),
        "plain": _engine(None, router=False),
    }
    assert {name: _shape(engine) for name, engine in built.items()} == expected


def test_routing_without_a_retriever_does_nothing() -> None:
    assert _shape(_engine(None, router=True)) == _shape(_engine(None, router=False))


def test_with_routing_on_the_graph_gains_a_router_and_a_not_found_step() -> None:
    nodes, edges = _shape(_engine(_found(), router=True))
    assert {"router", "not_found", "retrieve", "generate"} <= set(nodes)
    assert ("__start__", "router", False) in edges and ("not_found", "__end__", False) in edges


def test_get_engine_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRAPH_ROUTER", "true")
    get_settings.cache_clear()
    try:
        engine = get_engine(llm=FakeChatModel(), retriever=_found(), tools=[])
        assert not engine.router_enabled  # type: ignore[attr-defined]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_routing_off_still_lets_the_ai_improvise_like_before() -> None:
    llm = FakeChatModel(reply="Mars dress code: a spacesuit!")
    result = _engine(SpyRetriever([]), llm, router=False).invoke("What is the dress code on Mars?", [], "s")
    assert result.answer == "Mars dress code: a spacesuit!" and len(llm.calls) == 1  # the classic behaviour


# ---- the routed behaviour ------------------------------------------------------------------------


def test_a_question_the_documents_cannot_answer_gets_the_fixed_reply_and_no_ai_call() -> None:
    llm, retriever = FakeChatModel(reply="improvised!"), SpyRetriever([])
    result = _engine(retriever, llm).invoke("What is the dress code on Mars?", [], "s")
    assert result.answer == NOT_FOUND_ANSWER and result.sources == []
    assert llm.calls == [] and retriever.asked == 1  # it searched, found nothing, and did not bother the AI


def test_a_question_the_documents_can_answer_is_answered_normally() -> None:
    llm, retriever = FakeChatModel(reply="24 days"), _found()
    result = _engine(retriever, llm).invoke("How many days of leave do I get?", [], "s")
    assert result.answer == "24 days" and [s.source for s in result.sources] == ["leave.md"]
    assert "Annual leave is 24 days." in llm.prompt_text() and retriever.asked == 1


@pytest.mark.parametrize("message", ["hello", "thanks!", "my name is Priya", "what time is it?"])
def test_small_talk_skips_the_search_and_still_gets_an_answer(message: str) -> None:
    llm, retriever = FakeChatModel(reply="Hi!"), _found()
    result = _engine(retriever, llm).invoke(message, [], "s")
    assert result.answer == "Hi!" and result.sources == [] and retriever.asked == 0 and len(llm.calls) == 1


def test_a_sum_skips_the_search_and_still_uses_the_calculator() -> None:
    llm = FakeChatModel(reply="DONE", tool_name="calculator", tool_args={"expression": "25 * 4"})
    retriever = _found()
    engine = _engine(retriever, llm, tools=get_tools())
    # The fake model asks for its tool when a user message contains the trigger; keep the sum itself a pure sum.
    history = [Message(role="user", content=f"{TOOL_TRIGGER} hi"), Message(role="assistant", content="Hello!")]
    result = engine.invoke("what is 25 * 4?", history, "s")
    assert result.answer.startswith("DONE | tool said:") and "100" in result.answer and retriever.asked == 0
    assert result.sources == []


def test_a_follow_up_with_nothing_found_is_still_answered_from_the_conversation() -> None:
    llm, retriever = FakeChatModel(reply="Your name is Priya."), SpyRetriever([])
    history = [Message(role="user", content="My name is Priya"), Message(role="assistant", content="Nice to meet you")]
    result = _engine(retriever, llm).invoke("What is my name?", history, "s")
    assert result.answer == "Your name is Priya." and retriever.asked == 1 and len(llm.calls) == 1


def test_the_same_question_with_no_history_is_not_found() -> None:
    result = _engine(SpyRetriever([]), FakeChatModel(reply="x")).invoke("What is my name?", [], "s")
    assert result.answer == NOT_FOUND_ANSWER


def test_the_route_is_recorded_for_the_traces() -> None:
    engine = _engine(SpyRetriever([]))
    state = engine.graph.invoke(engine._start_state("What is the dress code on Mars?", []))
    assert state["route"] == DOCS and state["messages"][-1].text == NOT_FOUND_ANSWER


# ---- streaming and the other extras --------------------------------------------------------------


def test_the_not_found_reply_is_streamed_as_one_piece() -> None:
    events = list(
        _engine(SpyRetriever([]), FakeChatModel(reply="x")).stream("What is the dress code on Mars?", [], "s")
    )
    kinds = [e["type"] for e in events]
    assert kinds == ["token", "result"] and events[0]["text"] == NOT_FOUND_ANSWER
    assert events[-1]["result"].answer == NOT_FOUND_ANSWER


def test_a_normal_streamed_answer_is_not_sent_twice() -> None:
    events = list(_engine(_found(), FakeChatModel(reply="24 days")).stream("How many days of leave?", [], "s"))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "24 days"


def test_routing_works_with_conversation_memory() -> None:
    engine = _engine(_found(), FakeChatModel(reply="ok"), store=in_memory_store(), memory_summary=True)
    assert engine.invoke("hello", [], "chat-1").answer == "ok"
    assert engine.invoke("What is the dress code on Mars?", [], "chat-1").answer in ("ok", NOT_FOUND_ANSWER)


def test_routing_works_with_checkpoints(tmp_path: Path) -> None:
    saver = MemorySaver()
    engine = _engine(SpyRetriever([]), FakeChatModel(reply="ok"), checkpointer=saver)
    assert engine.invoke("What is the dress code on Mars?", [], "chat-1").answer == NOT_FOUND_ANSWER
    assert engine.invoke("hello", [], "chat-1").answer == "ok"
    assert list(saver.list(None)) == []  # finished answers clean up after themselves, as before


def test_the_not_found_answer_says_what_the_bot_can_do() -> None:
    assert (
        "documents" in NOT_FOUND_ANSWER
        and "arithmetic" in NOT_FOUND_ANSWER
        and routing.NOT_FOUND_ANSWER == NOT_FOUND_ANSWER
    )


@pytest.mark.parametrize(
    "message", ["hi, how many days of leave do I get?", "hello, what is the hotel limit in New York?"]
)
def test_a_greeting_in_front_of_a_real_question_still_searches_the_documents(message: str) -> None:
    assert classify(message, has_history=False) == DOCS
