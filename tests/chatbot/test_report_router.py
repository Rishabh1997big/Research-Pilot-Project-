"""Task T8: the router in report chats, the fixed "not in the report" reply, and follow-up rewriting."""

from __future__ import annotations

from typing import Any

import pytest

from app.chatbot.chat import routing
from app.chatbot.chat.engine import REPORT_REWRITE_INSTRUCTIONS, LangGraphEngine
from app.chatbot.models import Chunk, Message
from tests.chatbot.fakes import FakeChatModel, StaticRetriever

REPORT = "synthetic-ev-2w"


def _chunk() -> Chunk:
    return Chunk(
        id=f"{REPORT}:s3:0", doc_id=f"{REPORT}:s3", source="Section 3: Government policy", position=0,
        text="The Clean Ride subsidy pays 15,000 rupees per vehicle [3].",
        metadata={"report_id": REPORT, "source_urls": ["https://gov.example.net/x"], "source_titles": ["Notice"]},
    )


def _engine(chunks: list[Chunk], reply: str = "Answer [E1].", router: bool = True) -> tuple[Any, Any, Any]:
    llm, static = FakeChatModel(reply=reply), StaticRetriever(chunks)
    return LangGraphEngine(llm, static, [], router=router), llm, static


# --------------------------------------------------------------------------- classify


@pytest.mark.parametrize(
    ("message", "has_history", "report", "plain"),
    [
        ("thanks!", False, routing.CHAT, routing.CHAT),
        ("hello", False, routing.CHAT, routing.CHAT),
        ("FAME II subsidy", False, routing.DOCS, routing.FOLLOWUP),
        ("what is 15% of 200?", False, routing.DOCS, routing.CHAT),
        ("what is the date today?", False, routing.DOCS, routing.CHAT),
        ("and what about its cost?", True, routing.DOCS, routing.FOLLOWUP),
        ("What does the report say about subsidies?", False, routing.DOCS, routing.DOCS),
    ],
)
def test_classify_in_report_and_ordinary_chats(message: str, has_history: bool, report: str, plain: str) -> None:
    assert routing.classify(message, has_history, report_mode=True) == report
    assert routing.classify(message, has_history) == plain


# --------------------------------------------------------------------------- the fixed "not in the report" reply


def test_a_question_the_report_cannot_answer_gets_the_fixed_reply_without_a_model_call() -> None:
    engine, llm, static = _engine([])
    result = engine.invoke("What is the capital of France?", [], "s1", report_id=REPORT)
    assert result.answer == routing.REPORT_NOT_FOUND_ANSWER
    assert result.sources == [] and llm.calls == []
    assert static.filters == [{"report_id": REPORT}]


def test_ordinary_chats_keep_the_old_not_found_text() -> None:
    engine, llm, _ = _engine([])
    assert engine.invoke("What is the leave policy?", [], "s1").answer == routing.NOT_FOUND_ANSWER
    assert llm.calls == []


def test_small_talk_in_a_report_chat_gets_an_instant_reply_without_search_or_ai() -> None:
    # The user's decision: greetings are instant. A real model answered "hello" with the not-in-the-report reply.
    for greeting, start in (("thanks!", "You're welcome!"), ("hello", "Hi! Ask me anything"), ("bye", "Goodbye!")):
        engine, llm, static = _engine([_chunk()], reply="MODEL REPLY")
        answer = engine.invoke(greeting, [], "s1", report_id=REPORT).answer
        assert answer.startswith(start) and static.queries == [] and llm.calls == []


def test_small_talk_in_an_ordinary_chat_still_goes_to_the_model() -> None:
    engine, llm, _ = _engine([_chunk()], reply="Hello there.")
    assert engine.invoke("hello", [], "s1").answer == "Hello there." and len(llm.calls) == 1


def test_a_maths_question_in_a_report_chat_still_searches_the_report() -> None:
    engine, _, static = _engine([_chunk()])
    engine.invoke("what is 15% of 200?", [], "s1", report_id=REPORT)
    assert static.queries == ["what is 15% of 200?"]


def test_a_found_answer_is_generated_with_sources() -> None:
    engine, llm, _ = _engine([_chunk()], reply="It pays 15,000 rupees [E1].")
    result = engine.invoke("What does the subsidy pay?", [], "s1", report_id=REPORT)
    assert result.answer == "It pays 15,000 rupees [E1]." and result.sources[0].number == 1
    assert len(llm.calls) == 1


def test_streaming_the_not_found_reply_yields_one_token_and_the_result() -> None:
    engine, llm, _ = _engine([])
    events = list(engine.stream("What is the capital of France?", [], "s1", report_id=REPORT))
    assert [e["type"] for e in events] == ["token", "result"]
    assert events[0]["text"] == routing.REPORT_NOT_FOUND_ANSWER == events[1]["result"].answer
    assert llm.calls == []


# --------------------------------------------------------------------------- follow-ups


HISTORY = [
    Message(role="user", content="What does section 3 say about subsidies?"),
    Message(role="assistant", content="The Clean Ride subsidy pays 15,000 rupees per vehicle [E1]."),
]


def test_a_follow_up_in_a_report_chat_is_searched_as_typed_and_as_rewritten() -> None:
    engine, llm, static = _engine([_chunk()], reply="Clean Ride subsidy cost per vehicle")
    engine.invoke("and what about its cost?", HISTORY, "s1", report_id=REPORT)
    assert static.queries == ["and what about its cost?", "Clean Ride subsidy cost per vehicle"]
    assert static.filters == [{"report_id": REPORT}] * 2  # both searches stay inside the report
    assert REPORT_REWRITE_INSTRUCTIONS in str(llm.calls[0][0].content)
    assert "What does section 3 say about subsidies?" in str(llm.calls[0][1].content)


def test_the_first_question_of_a_report_chat_is_not_rewritten() -> None:
    engine, llm, static = _engine([_chunk()])
    engine.invoke("What does the subsidy pay?", [], "s1", report_id=REPORT)
    assert static.queries == ["What does the subsidy pay?"] and len(llm.calls) == 1


def test_ordinary_chats_do_not_rewrite_unless_switched_on() -> None:
    engine, llm, static = _engine([_chunk()], router=False)
    engine.invoke("and what about its cost?", HISTORY, "s1")
    assert static.queries == ["and what about its cost?"] and len(llm.calls) == 1


def test_a_failing_rewrite_falls_back_to_the_original_question() -> None:
    class FailingFirst(FakeChatModel):
        def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
            if not self.calls:
                self.calls.append(list(messages))
                raise RuntimeError("model down")
            return super()._generate(messages, *args, **kwargs)

    llm, static = FailingFirst(reply="ok [E1]."), StaticRetriever([_chunk()])
    engine = LangGraphEngine(llm, static, [], router=True)
    assert engine.invoke("and what about its cost?", HISTORY, "s1", report_id=REPORT).answer == "ok [E1]."
    assert static.queries == ["and what about its cost?"]


# --------------------------------------------------------------------------- setup warning


def test_report_chats_without_the_router_warn_once_and_still_work(caplog: pytest.LogCaptureFixture) -> None:
    engine, _, _ = _engine([_chunk()], router=False)
    for _ in range(3):
        assert engine.invoke("What does the subsidy pay?", [], "s1", report_id=REPORT).answer == "Answer [E1]."
    assert caplog.text.count("Report chats need GRAPH_ROUTER=true") == 1


def test_no_warning_with_the_router_on_or_in_ordinary_chats(caplog: pytest.LogCaptureFixture) -> None:
    _engine([_chunk()], router=True)[0].invoke("q", [], "s1", report_id=REPORT)
    _engine([_chunk()], router=False)[0].invoke("q", [], "s1")
    assert "GRAPH_ROUTER" not in caplog.text


# Real UI test, 29 Nov 2026: "What is this report about?" and "Give me the 3 most important findings" were answered
# "This is not in the report" because neither wording was recognised. (question, about the report, whole report);
# None = either is fine.
REPORT_LEVEL_WORDINGS = [
    ("What is this report about?", True, None),
    ("what's the report about", True, None),
    ("What is it about?", True, None),
    ("Tell me about this report", True, None),
    ("Describe the report", True, None),
    ("What topics does the report cover?", True, None),
    ("Give me the 3 most important findings", None, True),
    ("What are the top findings?", None, True),
    ("most important takeaways?", None, True),
    ("What are the key facts?", None, True),
    ("What are the highlights?", None, True),
    ("What are the report's conclusions?", None, True),
    ("give me the important results", None, True),
    # ordinary questions must stay ordinary
    ("What does the report say about productivity?", False, False),
    ("Which companies tried a 4-day work week?", False, False),
    ("Who are the key players in Japan?", False, False),
    ("What is the 4-day week?", False, False),
    ("What did Microsoft Japan find about productivity?", False, False),
    ("What is the most important driver of adoption?", False, False),
    ("How many hours do Japanese employees work?", False, False),
    ("What was it about Microsoft's trial that worked?", False, False),
    ("What is the biggest risk for small firms?", False, False),
]


@pytest.mark.parametrize(("question", "about", "wide"), REPORT_LEVEL_WORDINGS)
def test_report_level_wordings_are_recognised(question: str, about: bool | None, wide: bool | None) -> None:
    from app.chatbot.chat import routing

    if about is not None:
        assert routing.is_about_report(question) is about
    if wide is not None:
        assert routing.is_report_wide(question) is wide
