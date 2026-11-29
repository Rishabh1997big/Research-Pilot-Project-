"""C1: report chats show the report's own source numbers [n] (with links) instead of the excerpt markers [E#]."""

from __future__ import annotations

from typing import Any

from app.chatbot.chat.citations import strip_report_numbers, to_report_numbers
from app.chatbot.models import EngineResult, Message, Source
from app.chatbot.services import _answer_message, _history_for_engine

IEA, BNEF, REUTERS = "https://iea.org/x", "https://bnef.com/y", "https://reuters.com/z"


def two_source_excerpt(number: int = 1) -> Source:
    return Source(
        source="Section 1: Market", chunk_id="r:s1:0", number=number, source_ids=[3, 5],
        source_titles=["IEA outlook", "BNEF battery survey"], urls=[IEA, BNEF],
        excerpt="Global EV sales reached 17 million in 2024 [3]. Battery prices fell 20% over the year [5].",
    )  # fmt: skip


def one_source_excerpt(number: int = 2) -> Source:
    return Source(source="Section 2: China", chunk_id="r:s2:0", number=number, source_ids=[7],
                  source_titles=["Reuters"], urls=[REUTERS], excerpt="China made 60% of EVs [7].")  # fmt: skip


def test_each_sentence_gets_the_report_number_of_the_source_that_says_it() -> None:
    answer = "EV sales hit 17 million in 2024 [E1]. Battery prices dropped 20% [E1]. China built most EVs [E2]."
    text, citations = to_report_numbers(answer, [two_source_excerpt(), one_source_excerpt()])
    assert text == "EV sales hit 17 million in 2024 [3]. Battery prices dropped 20% [5]. China built most EVs [7]."
    assert [(c.number, c.title, c.url) for c in citations] == [
        (3, "IEA outlook", IEA), (5, "BNEF battery survey", BNEF), (7, "Reuters", REUTERS),
    ]  # fmt: skip


def test_several_excerpts_after_one_sentence_give_all_their_numbers_once() -> None:
    text, _ = to_report_numbers("Both trends continued [E1][E2].", [two_source_excerpt(), one_source_excerpt()])
    assert text == "Both trends continued [3][5][7]."


def test_with_no_matching_sentence_the_excerpt_gives_all_its_sources() -> None:
    text, citations = to_report_numbers("Something else entirely [E1].", [two_source_excerpt()])
    assert text == "Something else entirely [3][5]." and len(citations) == 2


def test_an_excerpt_without_web_sources_or_an_unknown_excerpt_loses_its_marker() -> None:
    card = Source(source="About this report", chunk_id="card", number=3)
    text, citations = to_report_numbers("The report has 12 sources [E3]. Unknown [E9].", [card])
    assert text == "The report has 12 sources. Unknown." and citations == []


def test_answers_without_markers_are_unchanged() -> None:
    for answer in ("This is not in the report.", "Hi! Ask me anything.", ""):
        assert to_report_numbers(answer, [two_source_excerpt()]) == (answer, [])


def test_the_excerpt_text_is_never_sent_to_clients() -> None:
    assert "excerpt" not in two_source_excerpt().model_dump()


def test_report_chat_answers_are_saved_with_report_numbers_and_citations() -> None:
    result = EngineResult(answer="EV sales hit 17 million in 2024 [E1].", sources=[two_source_excerpt()])
    message = _answer_message(result, "report-1")
    assert message.content == "EV sales hit 17 million in 2024 [3]." and [c.number for c in message.citations] == [3]
    assert message.sources == result.sources, "the excerpt list is still returned as before"


def test_ordinary_chats_are_saved_exactly_as_before() -> None:
    result = EngineResult(answer="From the handbook [1].", sources=[])
    message = _answer_message(result, None)
    assert message.content == "From the handbook [1]." and message.citations == []


def test_earlier_report_answers_reach_the_ai_without_their_numbers() -> None:
    cited = Message(role="assistant", content="Sales hit 17 million [3].", citations=[{"number": 3}])  # type: ignore[list-item]
    history: list[Any] = [Message(role="user", content="How many [EVs]?"), cited]
    report = _history_for_engine(history, "report-1")
    assert report[1].content == "Sales hit 17 million." and report[0].content == "How many [EVs]?"
    assert cited.content == "Sales hit 17 million [3].", "the saved chat is not changed"
    assert _history_for_engine(history, None) is history, "ordinary chats: unchanged"


def test_strip_report_numbers() -> None:
    assert strip_report_numbers("A [1]. B [2][3], C [4, 5].") == "A. B, C."
