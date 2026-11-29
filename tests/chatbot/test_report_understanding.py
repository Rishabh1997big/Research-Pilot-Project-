"""Report chats: typos and shorthand, questions about the report itself, and questions with a false premise.

Step 1 baseline on 6 real reports (241 questions): messy questions found their section 78% of the time and 11% were
wrongly refused ("whats the markt share of top 5 cos"); 12 of 14 questions about the report itself ("How many sources
does this report use?") were refused because the answer is in its structure, not its text; questions that assume a
false claim ("Why does the report say the market shrank in 2026?") found the right section 67% of the time.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.chatbot.chat import routing
from app.chatbot.chat.engine import (
    REPORT_CARD_INSTRUCTIONS,
    REPORT_PREMISE_INSTRUCTIONS,
    REPORT_WIDE_INSTRUCTIONS,
    LangGraphEngine,
)
from app.chatbot.chat.report_card import CARD_TITLE, build_card
from app.chatbot.chat.spelling import correct, vocabulary
from app.chatbot.models import Chunk, Message
from tests.chatbot.test_report_rewrite_recall import RewritingModel, StoreBackedRetriever

REPORT = "qc"


def _chunk(section: int, title: str, text: str, sources: list[tuple[int, str, str]], position: int = 0) -> Chunk:
    return Chunk(
        id=f"{REPORT}:s{section}:{position}", doc_id=f"{REPORT}:s{section}", source=f"Section {section}: {title}",
        position=position, text=text,
        metadata={"kind": "report", "report_id": REPORT, "report_title": "Quick Commerce in India",
                  "section_title": title, "section_index": section, "source_ids": [n for n, _, _ in sources],
                  "source_titles": [t for _, t, _ in sources], "source_urls": [u for _, _, u in sources]},
    )  # fmt: skip


INTRO = _chunk(1, "Introduction", "The top five companies account for approximately 96% of the market [1]. Dark "
               "stores are 4,000-square-foot warehouses [2].",
               [(1, "Market report", "https://www.mordor.com/a"), (2, "Dark stores", "https://news.example.org/b")])
CATEGORIES = _chunk(3, "Category Expansion", "Grocery and staples held a 60.92% share in 2026 [3].",
                    [(3, "Categories", "https://www.mordor.com/c")])
EMPTY = _chunk(4, "Regulation", "No reliable information was found for this section.", [])
OUTLOOK = _chunk(5, "Future Outlook", "The market was valued at over $1.5 billion in 2024 [4].",
                 [(4, "RedSeer", "https://redseer.com/d")])
ALL = [OUTLOOK, EMPTY, CATEGORIES, INTRO]  # stored out of order on purpose


# --------------------------------------------------------------------------- spelling


@pytest.fixture
def vocab() -> Any:
    return vocabulary(c.text + " " + c.metadata["section_title"] for c in ALL)


@pytest.mark.parametrize(
    ("typed", "fixed"),
    [
        ("whats the markt share of top 5 cos", "what is the market share of top 5 companies"),
        ("how big are dark stoers", "how big are dark stores"),
        ("grocry share in 2026", "grocery share in 2026"),
        ("genai mkt", "generative ai market"),
    ],
)
def test_typos_and_shorthand_are_fixed_with_the_reports_own_words(typed: str, fixed: str, vocab: Any) -> None:
    assert correct(typed, vocab) == fixed


@pytest.mark.parametrize(
    "question",
    [
        "What is the capital of Australia?",  # words the report does not have are left alone
        "What share of the market do the top five companies hold?",  # a clean question is unchanged
        "Which markets grow faster?",  # another form of a report word is not a typo
        "Who leads?",  # short words are never touched
    ],
)
def test_clean_and_unrelated_questions_are_not_changed(question: str, vocab: Any) -> None:
    assert correct(question, vocab) == question


def test_an_ambiguous_typo_is_left_alone() -> None:
    vocab = vocabulary(["cart card"])  # "carx" is one edit from both
    assert correct("carx", vocab) == "carx"


# --------------------------------------------------------------------------- the report card


def test_the_card_lists_sources_websites_and_sections_from_the_reports_data() -> None:
    card = build_card(ALL)
    assert card is not None and card.source == CARD_TITLE and card.metadata["kind"] == "report_card"
    text = card.text
    assert 'About this report: "Quick Commerce in India". It has 4 sources from 3 websites and 4 sections.' in text
    assert "Websites cited: mordor.com, news.example.org, redseer.com." in text
    assert "1. Introduction; 3. Category Expansion; 4. Regulation (no reliable information" in text
    assert "Source 2: Dark stores (https://news.example.org/b)" in text
    assert card.metadata["source_ids"] == [1, 2, 3, 4]


def test_no_chunks_no_card() -> None:
    assert build_card([]) is None


# --------------------------------------------------------------------------- routing


@pytest.mark.parametrize(
    ("question", "about", "premise", "wide"),
    [
        ("How many sources does this report use?", True, False, False),
        ("Which websites does the report cite?", True, False, False),
        ("Which sections does the report have?", True, False, False),
        ("how reliable is this report?", True, False, False),
        ("What are the sources of revenue?", False, False, False),  # about the topic, not the report
        ("Why does the report say the market shrank in 2026?", False, True, False),
        ("Why is the Netherlands the top performer in European vertical farming?", False, True, False),
        ("Why did the market grow?", False, False, False),  # a real question, no claim to check
        ("Which language wins overall according to the report?", False, False, True),
        ("What are the pros and cons of each language?", False, False, True),
        ("What does the report say about costs?", False, False, False),  # one topic, not the whole report
    ],
)
def test_routing_rules(question: str, about: bool, premise: bool, wide: bool) -> None:
    assert routing.is_about_report(question) is about
    assert routing.is_premise_question(question) is premise
    assert routing.is_report_wide(question) is wide


# --------------------------------------------------------------------------- the search step, end to end


def _ask(question: str, retriever: Any, history: list[Message] | None = None) -> Any:
    llm = RewritingModel(reply="The report has 4 sources [E1].", rewrite="REWRITTEN")
    engine = LangGraphEngine(llm, retriever, [], router=True, score_margin=0.10)
    return engine.invoke(question, history or [], "s1", report_id=REPORT), llm


def test_a_question_about_the_report_gets_the_card_and_its_instructions() -> None:
    retriever = StoreBackedRetriever(ALL)
    result, llm = _ask("How many sources does this report use?", retriever)
    assert result.sources[0].section == CARD_TITLE and result.answer != routing.REPORT_NOT_FOUND_ANSWER
    system = str(llm.calls[-1][0].content)
    assert REPORT_CARD_INSTRUCTIONS in system and "It has 4 sources from 3 websites" in system


def test_a_false_premise_question_reads_the_whole_report_with_the_premise_check() -> None:
    retriever = StoreBackedRetriever(ALL)
    result, llm = _ask("Why does the report say the market shrank in 2024?", retriever)
    assert retriever.queries == []  # no search: the claim is checked against the whole report
    assert [s.section for s in result.sources][0] == "Section 1: Introduction"  # reading order
    system = str(llm.calls[-1][0].content)
    assert REPORT_PREMISE_INSTRUCTIONS in system and REPORT_WIDE_INSTRUCTIONS not in system


def test_every_answer_is_told_to_correct_a_false_assumption() -> None:
    retriever = StoreBackedRetriever(ALL, {"What share is groceries?": [(CATEGORIES, 0.9)]})
    _, llm = _ask("What share is groceries?", retriever)
    assert "say so first" in str(llm.calls[-1][0].content)


def test_a_misspelt_question_is_also_searched_corrected_and_the_results_merged() -> None:
    fixed = "what is the market share of top 5 companies"
    retriever = StoreBackedRetriever(ALL, {fixed: [(INTRO, 0.95)]})  # only the corrected wording finds it
    result, _ = _ask("whats the markt share of top 5 cos", retriever)
    assert retriever.queries == ["whats the markt share of top 5 cos", fixed]
    assert [s.section for s in result.sources] == ["Section 1: Introduction"]
    assert result.answer != routing.REPORT_NOT_FOUND_ANSWER


def test_a_clean_question_is_searched_once() -> None:
    question = "What share did grocery and staples hold in 2026?"
    retriever = StoreBackedRetriever(ALL, {question: [(CATEGORIES, 0.95)]})
    _ask(question, retriever)
    assert retriever.queries == [question]


def test_without_a_store_the_normal_search_is_used_for_every_kind_of_question() -> None:
    from tests.chatbot.test_report_rewrite_recall import ByQueryRetriever

    for question in ("How many sources does this report use?", "Why does the report say it shrank?"):
        retriever = ByQueryRetriever({})
        result, _ = _ask(question, retriever)
        assert retriever.queries == [question] and result.answer == routing.REPORT_NOT_FOUND_ANSWER


def test_a_short_phrase_is_also_searched_as_a_question() -> None:
    retriever = StoreBackedRetriever(ALL, {"What does the report say about Big Tech?": [(OUTLOOK, 0.9)]})
    result, _ = _ask("Big Tech", retriever)
    assert retriever.queries == ["Big Tech", "What does the report say about Big Tech?"]
    assert result.sources and result.answer != routing.REPORT_NOT_FOUND_ANSWER


def test_a_clean_question_the_report_cannot_answer_is_refused_without_a_model_call() -> None:
    retriever = StoreBackedRetriever(ALL)
    result, llm = _ask("What is the capital of France?", retriever)
    assert result.answer == routing.REPORT_NOT_FOUND_ANSWER and llm.calls == []


def test_a_garbled_question_that_finds_nothing_gets_one_clean_up_try() -> None:
    retriever = StoreBackedRetriever(ALL, {"CLEAN": [(INTRO, 0.9)]})
    llm = RewritingModel(reply="Answer [E1].", rewrite="unused")

    class CleanUp(RewritingModel):
        def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
            if "correctly spelled search question" in str(messages[0].content):
                from langchain_core.messages import AIMessage
                from langchain_core.outputs import ChatGeneration, ChatResult

                self.calls.append(list(messages))
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="CLEAN"))])
            return super()._generate(messages, *args, **kwargs)

    llm = CleanUp(reply="Answer [E1].", rewrite="unused")
    engine = LangGraphEngine(llm, retriever, [], router=True, score_margin=0.10)
    result = engine.invoke("who bcaks the qwzx?", [], "s1", report_id=REPORT)
    assert retriever.queries[-1] == "CLEAN" and result.sources and result.answer != routing.REPORT_NOT_FOUND_ANSWER



def test_special_questions_replace_the_not_found_rule_instead_of_contradicting_it() -> None:
    # Real model: with "reply exactly with the not-found text" still in the prompt, it refused 3 of 18 premise questions
    cases = {
        "Why does the report say the market shrank in 2024?": "reply exactly with",  # must NOT appear
        "How many sources does this report use?": "only if the excerpts have nothing at all to do",
        "Summarise the report": "only if the excerpts have nothing at all to do",
    }
    for question, marker in cases.items():
        _, llm = _ask(question, StoreBackedRetriever(ALL))
        system = str(llm.calls[-1][0].content)
        if question.startswith("Why"):
            assert "reply exactly with" not in system.lower() and "The report does not say that" in system
        else:
            assert marker in system and system.count(routing.REPORT_NOT_FOUND_ANSWER) == 1
    retriever = StoreBackedRetriever(ALL, {"What share is groceries?": [(CATEGORIES, 0.9)]})
    _, llm = _ask("What share is groceries?", retriever)
    assert "reply exactly with: " + routing.REPORT_NOT_FOUND_ANSWER in str(llm.calls[-1][0].content)



# --------------------------------------------------------------------------- the instant greeting


def test_hello_names_the_report_and_suggests_questions_from_its_written_sections() -> None:
    from app.chatbot.chat.report_card import greeting

    reply = greeting("hello", ALL)
    assert reply.startswith('Hi! Ask me anything about the report "Quick Commerce in India".')
    assert "What does the report say about Introduction?" in reply
    assert "regulation" not in reply.lower()  # a section with no reliable information is not suggested
    assert "How many sources does this report use?" in reply


@pytest.mark.parametrize(
    ("message", "start"),
    [("thanks a lot", "You're welcome!"), ("bye", "Goodbye!"), ("who are you?", "I'm the research assistant"),
     ("good morning", "Hi! Ask me anything")],
)  # fmt: skip
def test_each_kind_of_small_talk_gets_its_own_reply(message: str, start: str) -> None:
    from app.chatbot.chat.report_card import greeting

    assert greeting(message, ALL).startswith(start)


def test_a_greeting_in_a_report_chat_never_calls_the_model_or_searches() -> None:
    retriever = StoreBackedRetriever(ALL)
    result, llm = _ask("hello", retriever)
    assert llm.calls == [] and retriever.queries == [] and result.sources == []
    assert "Quick Commerce in India" in result.answer


# --------------------------------------------------------------------------- C2: English only, C4: "does not cover"


@pytest.mark.parametrize(
    "message",
    ["इस रिपोर्ट का सारांश दो", "この報告書を要約して", "这份报告的主要发现是什么？", "Какие основные выводы?",
     "¿Cuáles son los principales hallazgos del informe?", "Quels sont les principaux résultats du rapport ?",
     "Was sind die wichtigsten Ergebnisse des Berichts?", "Quais são as principais conclusões do relatório?",
     "Quali sono i risultati principali del rapporto?"],
)  # fmt: skip
def test_another_language_gets_the_instant_english_only_reply(message: str) -> None:
    retriever = StoreBackedRetriever(ALL)
    result, llm = _ask(message, retriever)
    assert llm.calls == [] and retriever.queries == [] and result.sources == []
    assert result.answer.startswith("I can only answer in English for now.")
    assert "Quick Commerce in India" in result.answer


@pytest.mark.parametrize(
    "message",
    ["wat is the totl cost of elctric buses", "What is 働き方改革?", "What did the Ministerio de Economía say?",
     "café prices in São Paulo", "Is Pix better than UPI?", "La Niña effects?", "summary pls", "tl;dr",
     "Compare Tokio Marine and Sompo", "Who is Jean-Luc Mélenchon?"],
)  # fmt: skip
def test_english_with_typos_or_foreign_names_is_never_taken_for_another_language(message: str) -> None:
    from app.chatbot.chat.language import is_other_language

    assert not is_other_language(message)


def test_ordinary_chats_route_other_languages_exactly_as_before() -> None:
    assert routing.classify("¿Cuáles son los principales hallazgos del informe?", False, report_mode=False) == "docs"
    assert routing.classify("Quels sont les principaux résultats ?", False, report_mode=True) == "chat"


def test_the_ai_is_told_to_say_plainly_when_the_report_does_not_cover_something() -> None:
    from app.chatbot.chat.engine import NOT_FOUND_RULE_PREMISE, REPORT_RAG_INSTRUCTIONS

    # ordinary questions: a subject the report does not cover gets the plain fixed reply; only a contradicted claim is
    # corrected with "The report does not say that" (it used to be said for anything the report "does not state")
    assert "contradict or do not state" not in REPORT_RAG_INSTRUCTIONS
    assert "The report does not say that" in REPORT_RAG_INSTRUCTIONS
    # questions with a claim (the fixed reply is switched off for them): "does not cover" for a subject never mentioned
    assert "The report does not cover" in NOT_FOUND_RULE_PREMISE
    assert "The report does not say that" in NOT_FOUND_RULE_PREMISE
    _, llm = _ask("Why does the report say quick commerce is banned in India?", StoreBackedRetriever(ALL))
    assert "The report does not cover" in str(llm.calls[-1][0].content)
