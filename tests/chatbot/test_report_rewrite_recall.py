"""Report chats: a follow-up rewrite must never hide the section that answers the question.

Found in a real run (report "Vertical farming economics in Europe"): after "How big was the European vertical farming
market in 2025?", the question "What share of operating costs is energy?" was rewritten by the model into "European
vertical farming market energy share of operating costs". The topic words are in almost every section, so the one
section with the answer ("Energy expenses constitute 25% to 35% of operating costs") fell out of the results and the
chat replied "This is not in the report". Now the question is always searched as typed as well, and the results of
both searches are merged.
"""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.chatbot.chat import routing
from app.chatbot.chat.engine import REPORT_REWRITE_INSTRUCTIONS, LangGraphEngine, _merge_searches
from app.chatbot.models import Chunk, Message, RetrievedChunk
from app.chatbot.vectordb.hybrid import KeywordIndex
from tests.chatbot.fakes import FakeChatModel

REPORT = "vf-europe"
TOPIC_REWRITE = "European vertical farming market energy share of operating costs"
QUESTION = "What share of operating costs is energy?"
HISTORY = [
    Message(role="user", content="How big was the European vertical farming market in 2025?"),
    Message(role="assistant", content="It was valued at USD 2,820 million in 2025 [E1]."),
]


def _chunk(section: int, title: str, text: str) -> Chunk:
    return Chunk(
        id=f"{REPORT}:s{section}:0", doc_id=f"{REPORT}:s{section}", source=f"Section {section}: {title}", position=0,
        text=text,
        metadata={"kind": "report", "report_id": REPORT, "section_title": title,
                  "source_urls": ["https://example.org/a"], "source_titles": ["A"]},
    )  # fmt: skip


MARKET = _chunk(1, "Market Context", "The European vertical farming market was valued at USD 2,820 million in 2025.")
OUTLOOK = _chunk(5, "Future Outlook", "The European vertical farming market is projected to reach USD 3,450 million.")
COSTS = _chunk(3, "Operational Cost Factors", "Energy expenses constitute 25% to 35% of operating costs.")


class ByQueryRetriever:
    """A retriever whose results depend on the query, like the real one: `results[query]`, else nothing."""

    def __init__(self, results: dict[str, list[tuple[Chunk, float]]]) -> None:
        self.results = results
        self.queries: list[str] = []
        self.filters: list[dict[str, str] | None] = []

    def retrieve(self, query: str, k: int | None = None, filters: dict[str, str] | None = None) -> list[RetrievedChunk]:
        self.queries.append(query)
        self.filters.append(filters)
        return [RetrievedChunk(chunk=c, score=s) for c, s in self.results.get(query, [])]


class RewritingModel(FakeChatModel):
    """Answers the rewrite request with `rewrite` and everything else with `reply`."""

    rewrite: str = ""

    def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> ChatResult:
        first = messages[0] if messages else None
        if isinstance(first, SystemMessage) and str(first.content) == REPORT_REWRITE_INSTRUCTIONS:
            self.calls.append(list(messages))
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.rewrite))])
        return super()._generate(messages, *args, **kwargs)


MARGIN = 0.10  # SCORE_MARGIN default of the app
# Scores as the real reranker gave them for this report.
REAL_RESULTS = {
    QUESTION: [(COSTS, 0.9907), (MARKET, 0.0001)],
    TOPIC_REWRITE: [(MARKET, 0.9958), (OUTLOOK, 0.9931)],
}


def _ask(question: str, history: list[Message], rewrite: str, results: dict[str, list[tuple[Chunk, float]]]) -> Any:
    llm = RewritingModel(reply="Energy is 25% to 35% of operating costs [E1].", rewrite=rewrite)
    retriever = ByQueryRetriever(results)
    engine = LangGraphEngine(llm, retriever, [], router=True, score_margin=MARGIN)
    result = engine.invoke(question, history, "s1", report_id=REPORT)
    return result, llm, retriever


def test_the_real_failure_a_rewrite_that_adds_the_topic_no_longer_hides_the_answer() -> None:
    result, llm, retriever = _ask(QUESTION, HISTORY, TOPIC_REWRITE, REAL_RESULTS)
    assert retriever.queries == [QUESTION, TOPIC_REWRITE]
    assert "Energy expenses constitute 25% to 35%" in llm.calls[-1][0].content  # the answering prompt has it
    assert "Section 3: Operational Cost Factors" in [s.section for s in result.sources]
    assert result.answer != routing.REPORT_NOT_FOUND_ANSWER


def test_a_real_follow_up_still_finds_what_only_the_rewrite_finds() -> None:
    results = {"which of those is biggest?": [(OUTLOOK, 0.02)], "largest operating cost": [(COSTS, 0.97)]}
    result, _, retriever = _ask("which of those is biggest?", HISTORY, "largest operating cost", results)
    assert retriever.queries == ["which of those is biggest?", "largest operating cost"]
    sections = [s.section for s in result.sources]
    assert "Section 3: Operational Cost Factors" in sections
    assert "Section 5: Future Outlook" not in sections  # the weak hit of the vague wording is dropped by the margin


def test_both_searches_stay_inside_the_report() -> None:
    _, _, retriever = _ask(QUESTION, HISTORY, TOPIC_REWRITE, REAL_RESULTS)
    assert retriever.filters == [{"report_id": REPORT}, {"report_id": REPORT}]


def test_a_first_question_is_searched_once_with_no_rewrite_call() -> None:
    result, llm, retriever = _ask(QUESTION, [], TOPIC_REWRITE, REAL_RESULTS)
    assert retriever.queries == [QUESTION] and len(llm.calls) == 1
    assert "Section 3: Operational Cost Factors" in [s.section for s in result.sources]


def test_an_unchanged_rewrite_does_not_search_twice() -> None:
    _, _, retriever = _ask(QUESTION, HISTORY, "  what share of OPERATING costs is energy? ", REAL_RESULTS)
    assert retriever.queries == [QUESTION]


def test_the_report_rewrite_instructions_forbid_adding_the_topic() -> None:
    _, llm, _ = _ask(QUESTION, HISTORY, TOPIC_REWRITE, REAL_RESULTS)
    assert llm.calls[0][0].content == REPORT_REWRITE_INSTRUCTIONS
    assert "never add the report's title, subject" in REPORT_REWRITE_INSTRUCTIONS


def test_ordinary_chats_are_unchanged_only_the_rewrite_is_searched() -> None:
    llm = FakeChatModel(reply="rewritten query")
    retriever = ByQueryRetriever({})
    LangGraphEngine(llm, retriever, [], rewrite_queries=True).invoke("and in other cities?", HISTORY, "s1")
    assert retriever.queries == ["rewritten query"]


# --------------------------------------------------------------------------- merging


def _hits(*pairs: tuple[Chunk, float]) -> list[RetrievedChunk]:
    return [RetrievedChunk(chunk=c, score=s) for c, s in pairs]


def test_merge_keeps_the_best_of_each_search_even_when_the_other_scores_higher() -> None:
    other = _chunk(4, "Economic Challenges", "Rising cost and volatility.")
    first = _hits((COSTS, 0.90))
    second = _hits((MARKET, 0.99), (OUTLOOK, 0.98), (other, 0.97))
    merged = _merge_searches(first, second)
    assert [h.chunk.id for h in merged] == [MARKET.id, OUTLOOK.id, other.id, COSTS.id]  # 3 + 1, best first


def test_merge_keeps_one_copy_with_the_better_score() -> None:
    merged = _merge_searches(_hits((COSTS, 0.5), (MARKET, 0.4)), _hits((COSTS, 0.9)))
    assert [(h.chunk.id, h.score) for h in merged] == [(COSTS.id, 0.9), (MARKET.id, 0.4)]


def test_merge_of_empty_results() -> None:
    assert _merge_searches([], []) == []
    assert [h.chunk.id for h in _merge_searches([], _hits((COSTS, 0.3)))] == [COSTS.id]


# --------------------------------------------------------------------------- keyword search


def test_keyword_search_finds_a_report_section_by_its_heading() -> None:
    index = KeywordIndex([MARKET, OUTLOOK, COSTS])  # BM25 needs 3+ documents for non-zero word weights
    assert [h.chunk.id for h in index.search("operational cost factors", 2)][0] == COSTS.id
    assert [h.chunk.id for h in index.search("factors", 2)] == [COSTS.id]  # "factors" is only in the heading


def test_keyword_search_of_ordinary_documents_ignores_section_titles() -> None:
    plain = Chunk(id="d:0", doc_id="d", source="hr.md", position=0, text="Leave policy text.",
                  metadata={"section_title": "Holidays"})  # fmt: skip
    assert KeywordIndex([plain]).search("holidays", 1) == []


# --------------------------------------------------------------------------- whole-report questions
# Found in a real run: "give me conflicts between different reports" on a market-size report. The estimates (USD
# 40.14 billion for 2025 from one firm, 26.6 billion for 2024 from another) were in two sections, but no single
# passage answers "conflicts", the reranker scored every passage ~0.00001 (floor 0.0005), and the chat replied
# "This is not in the report" without asking the model.


class StoreBackedRetriever(ByQueryRetriever):
    """Like the real stack: a wrapper (`.inner`) around a retriever that has the vector `.store`."""

    def __init__(self, chunks: list[Chunk], results: dict[str, list[tuple[Chunk, float]]] | None = None) -> None:
        super().__init__(results or {})
        store = type("Store", (), {})()
        store.all_chunks = lambda filters=None: [  # type: ignore[attr-defined]
            c for c in chunks if not filters or all(c.metadata.get(k) == v for k, v in filters.items())
        ]
        self.inner = type("Inner", (), {"store": store})()


def _wide(question: str, retriever: Any, history: list[Message] | None = None) -> Any:
    llm = RewritingModel(reply="Mordor says 40.14 [E1]; Grand View says 26.6 [E2].", rewrite="REWRITTEN")
    engine = LangGraphEngine(llm, retriever, [], router=True, score_margin=MARGIN)
    return engine.invoke(question, history or [], "s1", report_id=REPORT), llm


OTHER_REPORT = Chunk(id="other:s1:0", doc_id="other:s1", source="Section 1: X", position=0, text="Other report.",
                     metadata={"kind": "report", "report_id": "other", "section_index": 1})  # fmt: skip


def _indexed(chunk: Chunk, index: int) -> Chunk:
    return chunk.model_copy(update={"metadata": {**chunk.metadata, "section_index": index}})


def test_a_conflicts_question_gets_the_whole_report_in_reading_order() -> None:
    chunks = [_indexed(OUTLOOK, 5), _indexed(COSTS, 3), _indexed(MARKET, 1), OTHER_REPORT]
    retriever = StoreBackedRetriever(chunks)  # the normal search would find NOTHING (as the reranker floor did)
    result, llm = _wide("give me conflicts between different reports", retriever)
    assert retriever.queries == []  # no search: the whole report was read instead
    assert [s.section for s in result.sources] == [
        "Section 1: Market Context", "Section 3: Operational Cost Factors", "Section 5: Future Outlook",
    ]  # fmt: skip  # reading order; the other report's chunk is never included
    assert result.answer != routing.REPORT_NOT_FOUND_ANSWER
    assert len(llm.calls) == 1  # no rewrite call either


def test_a_whole_report_question_after_earlier_messages_also_reads_the_whole_report() -> None:
    retriever = StoreBackedRetriever([_indexed(MARKET, 1), _indexed(OUTLOOK, 5)])
    result, _ = _wide("Do the market size estimates disagree?", retriever, HISTORY)
    assert retriever.queries == [] and len(result.sources) == 2


def test_the_whole_report_is_capped() -> None:
    from app.chatbot.chat.engine import WHOLE_REPORT_MAX_CHUNKS

    many = [_chunk(i, f"S{i}", f"text {i}").model_copy(update={"position": 0}) for i in range(1, 30)]
    many = [_indexed(c, i) for i, c in enumerate(many, 1)]
    result, _ = _wide("summarise the report", StoreBackedRetriever(many))
    assert len(result.sources) == WHOLE_REPORT_MAX_CHUNKS
    assert result.sources[0].section == "Section 1: S1"


def test_without_a_store_a_whole_report_question_uses_the_normal_search() -> None:
    retriever = ByQueryRetriever({"compare the forecasts": [(OUTLOOK, 0.9)]})
    result, _ = _wide("compare the forecasts", retriever)
    assert retriever.queries == ["compare the forecasts"]
    assert [s.section for s in result.sources] == ["Section 5: Future Outlook"]


def test_a_failing_store_falls_back_to_the_normal_search() -> None:
    retriever = StoreBackedRetriever([], {"compare the forecasts": [(OUTLOOK, 0.9)]})

    def boom(filters: Any = None) -> list[Chunk]:
        raise RuntimeError("store down")

    retriever.inner.store.all_chunks = boom
    result, _ = _wide("compare the forecasts", retriever)
    assert retriever.queries == ["compare the forecasts"] and len(result.sources) == 1


def test_an_ordinary_question_is_still_searched_not_read_whole() -> None:
    retriever = StoreBackedRetriever([_indexed(MARKET, 1), _indexed(COSTS, 3)], {QUESTION: [(COSTS, 0.99)]})
    result, _ = _wide(QUESTION, retriever)
    assert retriever.queries == [QUESTION] and [s.section for s in result.sources] == [COSTS.source]


@pytest.mark.parametrize(
    ("question", "wide"),
    [
        ("give me conflicts between different reports", True),
        ("Do the market size estimates disagree?", True),
        ("summarise the report", True),
        ("What are the key findings?", True),
        ("How do the different estimates compare?", True),
        ("Do the sources agree on the CAGR?", True),
        ("Give me an overview", True),
        ("What share of operating costs is energy?", False),
        ("How big was the market in 2025?", False),
        ("Who are the key players?", False),
        ("What drives the growth of the market?", False),
        ("write me a poem about cats", False),
    ],
)
def test_whole_report_questions_are_recognised(question: str, wide: bool) -> None:
    assert routing.is_report_wide(question) is wide


# A real model answered "give me conflicts between different reports" with the exact not-found reply although the
# whole report was sent: it had two growth estimates (45.3% vs 36.36% CAGR) but no excerpt literally "contains" a
# conflict. Whole-report questions now get instructions to compare, and "nothing conflicts" is an answer.


def test_a_whole_report_question_gets_the_compare_instructions() -> None:
    from app.chatbot.chat.engine import REPORT_WIDE_INSTRUCTIONS

    _, llm = _wide("give me conflicts between different reports", StoreBackedRetriever([_indexed(MARKET, 1)]))
    system = str(llm.calls[-1][0].content)
    assert REPORT_WIDE_INSTRUCTIONS in system
    assert "say so plainly" in REPORT_WIDE_INSTRUCTIONS  # no conflict is an answer, not a refusal
    assert system.index(REPORT_WIDE_INSTRUCTIONS) < system.index("[E1]")  # the rules come before the excerpts


def test_an_ordinary_question_does_not_get_the_compare_instructions() -> None:
    from app.chatbot.chat.engine import REPORT_WIDE_INSTRUCTIONS

    _, llm, _ = _ask(QUESTION, [], TOPIC_REWRITE, REAL_RESULTS)
    assert REPORT_WIDE_INSTRUCTIONS not in str(llm.calls[-1][0].content)
