"""The reranker reads a report chunk with its section title in front (as the embedder does); other chunks as before."""

from __future__ import annotations

from typing import Any

import pytest

from app.chatbot.vectordb.reranker import RerankingRetriever, rerank_text
from tests.chatbot.fakes import StaticRetriever, make_chunk


class Recording:
    model_name = "recording"

    def __init__(self) -> None:
        self.texts: list[str] = []

    def score(self, question: str, texts: list[str]) -> list[float]:
        self.texts = texts
        return [0.9] * len(texts)


def _report_chunk(text: str, title: Any) -> Any:
    chunk = make_chunk(text)
    chunk.metadata = {"kind": "report", "section_title": title}
    return chunk


def test_a_report_chunk_is_read_with_its_section_title() -> None:
    assert (
        rerank_text(_report_chunk("4200 scooters were sold.", "Market size")) == "Market size: 4200 scooters were sold."
    )


@pytest.mark.parametrize("title", [None, "", "   ", 7, ["x"]])
def test_a_missing_or_odd_title_leaves_the_text_alone(title: Any) -> None:
    assert rerank_text(_report_chunk("plain text", title)) == "plain text"


def test_an_ordinary_document_chunk_is_unchanged() -> None:
    chunk = make_chunk("Leave is 24 days.", source="leave.md")
    assert rerank_text(chunk) == "Leave is 24 days."


def test_a_chunk_without_metadata_is_unchanged() -> None:
    chunk = make_chunk("text")
    chunk.metadata = {}
    assert rerank_text(chunk) == "text"


def test_the_reranker_receives_the_titled_text_but_the_returned_chunks_are_untouched() -> None:
    reranker = Recording()
    first, second = _report_chunk("alpha body", "Alpha"), make_chunk("plain body")
    wrapped = RerankingRetriever(StaticRetriever([first, second]), reranker, keep=2)
    result = wrapped.retrieve("question")
    assert reranker.texts == ["Alpha: alpha body", "plain body"]
    assert {r.chunk.text for r in result} == {"alpha body", "plain body"}, "the stored chunk text is not changed"
