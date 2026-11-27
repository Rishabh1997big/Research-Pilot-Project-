"""Task T4: filters pass through every retriever layer; one keyword index per report."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.chatbot.models import Chunk, RetrievedChunk
from app.chatbot.vectordb.hybrid import MAX_KEYWORD_INDEXES, HybridRetriever
from app.chatbot.vectordb.reranker import RerankingRetriever
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import HashEmbedder

EMBED = HashEmbedder()


def _chunk(report: str, section: str, position: int, text: str) -> Chunk:
    doc_id = f"{report}:{section}"
    return Chunk(
        id=f"{doc_id}:{position}", doc_id=doc_id, text=text, source=f"Section {section}", position=position,
        metadata={"report_id": report, "section_id": section},
    )


def _store(tmp_path: Path) -> JsonVectorStore:
    store = JsonVectorStore(tmp_path / "store")
    chunks = [
        _chunk("A", "s1", 0, "Voltra Motors sold scooters in Examplestan"),
        _chunk("A", "s2", 0, "The Clean Ride subsidy pays per vehicle"),
        _chunk("A", "s3", 0, "Battery swapping stations grew"),
        # Report B is about the same words, and a better match for the question below.
        _chunk("B", "s1", 0, "Clean Ride subsidy Clean Ride subsidy pays per vehicle in another country"),
        _chunk("B", "s2", 0, "Remote work productivity at Northfield"),
    ]
    store.add(chunks, EMBED.embed_documents([c.text for c in chunks]))
    return store


class FakeReranker:
    model_name = "fake-reranker"

    def score(self, question: str, texts: list[str]) -> list[float]:
        return [0.9 - i * 0.1 for i in range(len(texts))]


def _layers(store: JsonVectorStore) -> dict[str, Any]:
    vector = VectorRetriever(store, EMBED, k=4)
    hybrid = HybridRetriever(VectorRetriever(store, EMBED, k=4), candidates=6)
    reranked = RerankingRetriever(HybridRetriever(VectorRetriever(store, EMBED, k=4), candidates=6), FakeReranker(),
                                  candidates=6, keep=3)
    return {"vector": vector, "hybrid": hybrid, "reranked": reranked}


@pytest.mark.parametrize("layer", ["vector", "hybrid", "reranked"])
def test_every_layer_keeps_to_the_chosen_report(tmp_path: Path, layer: str) -> None:
    retriever = _layers(_store(tmp_path))[layer]
    hits = retriever.retrieve("Clean Ride subsidy per vehicle", filters={"report_id": "A"})
    assert hits, "report A does contain a matching chunk"
    assert {h.chunk.metadata["report_id"] for h in hits} == {"A"}
    unfiltered = retriever.retrieve("Clean Ride subsidy per vehicle")
    assert "B:s1:0" in {h.chunk.id for h in unfiltered}, "without a filter the better match in B is found"


@pytest.mark.parametrize("layer", ["vector", "hybrid", "reranked"])
def test_no_filter_gives_the_same_result_as_before(tmp_path: Path, layer: str) -> None:
    retriever = _layers(_store(tmp_path))[layer]
    first = [h.chunk.id for h in retriever.retrieve("scooters subsidy")]
    assert first == [h.chunk.id for h in retriever.retrieve("scooters subsidy", filters=None)]
    assert first == [h.chunk.id for h in retriever.retrieve("scooters subsidy", filters={})]


def test_a_filter_matching_nothing_returns_nothing(tmp_path: Path) -> None:
    for retriever in _layers(_store(tmp_path)).values():
        assert retriever.retrieve("subsidy", filters={"report_id": "missing"}) == []


def test_keyword_scores_for_a_report_ignore_other_reports(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hybrid = HybridRetriever(VectorRetriever(store, EMBED, k=4), candidates=6)
    before = [h.chunk.id for h in hybrid._keyword_search("Clean Ride subsidy", 5, {"report_id": "A"})]
    big = [_chunk("B", f"x{i}", 0, f"Clean Ride subsidy note {i}") for i in range(30)]
    store.add(big, EMBED.embed_documents([c.text for c in big]))
    after = [h.chunk.id for h in hybrid._keyword_search("Clean Ride subsidy", 5, {"report_id": "A"})]
    assert before == after == ["A:s2:0"]


def test_one_index_per_report_built_once_and_rebuilt_only_after_a_change(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hybrid = HybridRetriever(VectorRetriever(store, EMBED, k=4), candidates=6)
    for _ in range(3):
        hybrid.retrieve("subsidy", filters={"report_id": "A"})
        hybrid.retrieve("subsidy", filters={"report_id": "B"})
    assert hybrid.index_builds == 2  # one per report, reused afterwards
    extra = _chunk("B", "s9", 0, "new text")
    store.add([extra], EMBED.embed_documents([extra.text]))
    hybrid.retrieve("new text", filters={"report_id": "B"})
    assert hybrid.index_builds == 3
    assert "B:s9:0" in {h.chunk.id for h in hybrid._keyword_search("new text", 5, {"report_id": "B"})}


def test_the_number_of_cached_indexes_is_capped(tmp_path: Path) -> None:
    hybrid = HybridRetriever(VectorRetriever(_store(tmp_path), EMBED, k=4), candidates=6)
    for i in range(MAX_KEYWORD_INDEXES + 5):
        hybrid.retrieve("subsidy", filters={"report_id": f"r{i}"})
    assert len(hybrid._indexes) == MAX_KEYWORD_INDEXES


def test_keyword_failure_falls_back_to_meaning_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    hybrid = HybridRetriever(VectorRetriever(store, EMBED, k=4), candidates=6)

    def broken(*_args: Any) -> list[Chunk]:
        raise RuntimeError("index exploded")

    monkeypatch.setattr(store, "all_chunks", broken)
    hits = hybrid.retrieve("subsidy", filters={"report_id": "A"})
    assert hits and {h.chunk.metadata["report_id"] for h in hits} == {"A"}


def test_the_old_script_call_without_arguments_still_works(tmp_path: Path) -> None:
    hybrid = HybridRetriever(VectorRetriever(_store(tmp_path), EMBED, k=4), candidates=6)
    index = hybrid._keyword_index()  # scripts/compare_retrieval.py calls it like this
    assert index is not None and len(index.chunks) == 5


class OldStyleRetriever:
    """A retriever written before T4: no `filters` parameter (like the trainer's evaluator may use)."""

    def __init__(self, hits: list[RetrievedChunk]) -> None:
        self.hits = hits

    def retrieve(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        return self.hits[: k or len(self.hits)]


def test_reranker_still_wraps_an_old_style_retriever_without_filters() -> None:
    hits = [RetrievedChunk(chunk=_chunk("A", "s1", i, f"text {i}"), score=1.0) for i in range(3)]
    reranked = RerankingRetriever(OldStyleRetriever(hits), FakeReranker(), candidates=3, keep=2)
    assert len(reranked.retrieve("question")) == 2
