import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

from app.agents.research.errors import SearchUnavailable
from tests.research.fakes import FakeClock, FakeFetcher, FakeLLM, FakeSearch, fixture_text


class Answer(BaseModel):
    value: int


def test_fake_llm_replies_in_order_and_records_prompts():
    llm = FakeLLM(replies=["first", {"value": 2}, AIMessage(content="third")])

    assert llm.invoke("a").text == "first"
    assert llm.invoke([HumanMessage("b")]).text == '{"value": 2}'
    assert llm.invoke("c").text == "third"
    assert llm.calls == 3
    assert llm.prompt_texts() == ["a", "b", "c"]


def test_fake_llm_scripted_failures():
    llm = FakeLLM(replies=[Exception, ValueError("boom")])

    with pytest.raises(RuntimeError, match="scripted failure"):
        llm.invoke("x")
    with pytest.raises(ValueError, match="boom"):
        llm.invoke("x")
    with pytest.raises(RuntimeError, match="no scripted reply"):
        llm.invoke("x")


def test_fake_llm_structured_output_parses_the_next_reply():
    llm = FakeLLM(replies=['```json\n{"value": 7}\n```', "not json"])
    structured = llm.with_structured_output(Answer)

    assert structured.invoke("q") == Answer(value=7)
    with pytest.raises(OutputParserException):
        structured.invoke("q")


def test_fake_llm_responder_answers_from_the_prompt():
    llm = FakeLLM(responder=lambda messages: messages[-1].text.upper())

    assert llm.invoke("hello").text == "HELLO"


def test_fake_llm_reports_token_usage():
    assert FakeLLM(replies=["x"]).invoke("q").usage_metadata["output_tokens"] == 20


def test_fake_search_returns_hits_records_queries_and_fails_on_request():
    search = FakeSearch(fail_times=1)
    search.add("scooters", "https://example.com/a", "https://example.com/b")

    with pytest.raises(SearchUnavailable):
        search.search("scooters", 5)
    assert [h.url for h in search.search("scooters", 1, recent=True)] == ["https://example.com/a"]
    assert search.search("unknown", 5) == []
    assert search.queries == ["scooters", "scooters", "unknown"]
    assert search.recent_flags == [False, True, False]


def test_fake_fetcher_returns_pages_and_defaults_to_http_error():
    fetcher = FakeFetcher()
    fetcher.add_fixture("https://example.com/article", "article.html")
    fetcher.add("https://example.com/paywall", status="paywall")

    page = fetcher.fetch("https://example.com/article")
    assert page.status == "ok" and "412,000 units" in page.text and page.content_hash
    assert fetcher.fetch("https://example.com/paywall").status == "paywall"
    assert fetcher.fetch("https://example.com/missing").status == "http_error"
    assert fetcher.fetched == [
        "https://example.com/article",
        "https://example.com/paywall",
        "https://example.com/missing",
    ]


def test_fixture_text_keeps_paragraphs_and_drops_markup():
    text = fixture_text("article.html")

    assert "<" not in text and "\n\n" in text
    assert fixture_text("pdf_like.txt").startswith("Testland Electric Mobility Outlook")


def test_fake_clock_moves_only_when_told():
    clock = FakeClock()
    start, wall = clock.monotonic(), clock.time()

    clock.sleep(2.5)
    clock.advance(1)

    assert clock.monotonic() - start == 3.5
    assert clock.time() - wall == 3.5
    assert clock.slept == [2.5]
