"""C3: a report-chat question worded differently from the report still finds its excerpts (meaning similarity
fallback when the reranker's floor left nothing). Offline: fake search chain and fake embedding model."""

from __future__ import annotations

from typing import Any

from app.chatbot.chat import engine
from app.chatbot.models import Chunk, RetrievedChunk

QUESTION = "Which Big Tech companies are moving into health AI?"


def chunk(cid: str, text: str) -> Chunk:
    metadata = {"report_id": "r", "kind": "report"}
    return Chunk(id=cid, doc_id="r", text=text, source=f"Section {cid}", position=0, metadata=metadata)


BIG_TECH = chunk("s3", "The world's dominant technology firms (Microsoft, Amazon) entered consumer health AI [3].")
MARKET = chunk("s1", "The market will reach USD 251 billion by 2031 [1].")
RISKS = chunk("s4", "Software updates need new 510(k) applications [5].")


class Embedder:
    """Vectors by keyword: the question and the Big Tech excerpt point the same way."""

    def __init__(self, broken: bool = False) -> None:
        self.broken = broken

    def _vec(self, text: str) -> list[float]:
        t = text.lower()
        topics = [("tech", "firms"), ("market",), ("update", "510"), ("won", "cup")]
        return [1.0 if any(w in t for w in words) else 0.01 for words in topics]

    def embed_query(self, text: str) -> list[float]:
        if self.broken:
            raise RuntimeError("model download failed")
        return self._vec(text)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class Vector:
    def __init__(self, embedder: Any) -> None:
        self.embedder = embedder


class Hybrid:
    def __init__(self, hits: list[Chunk], embedder: Any) -> None:
        self.hits, self.inner, self.calls = hits, Vector(embedder), []

    def retrieve(self, query: str, k: int | None = None, filters: Any = None) -> list[RetrievedChunk]:
        self.calls.append(filters)
        return [RetrievedChunk(chunk=c, score=0.01) for c in self.hits][: k or 10]


class Reranking:
    """Like the real reranking retriever when its floor left nothing."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def retrieve(self, query: str, k: int | None = None, filters: Any = None) -> list[RetrievedChunk]:
        return []


def test_a_differently_worded_question_gets_the_closest_excerpts_in_meaning() -> None:
    hybrid = Hybrid([MARKET, RISKS, BIG_TECH], Embedder())
    hits = engine._similar_enough(Reranking(hybrid), QUESTION, "r")
    assert [h.chunk.id for h in hits][0] == "s3" and len(hits) <= engine.SIMILAR_KEEP
    assert hits[0].score >= engine.SIMILARITY_FLOOR
    assert hybrid.calls == [{"report_id": "r"}], "only this report is searched"


def test_an_unrelated_question_still_gets_nothing() -> None:
    hits = engine._similar_enough(Reranking(Hybrid([RISKS], Embedder())), "Who won the World Cup?", "r")
    assert hits == []


def test_without_an_embedding_model_or_when_it_fails_nothing_changes() -> None:
    class Plain:
        def retrieve(self, *args: Any, **kwargs: Any) -> list[RetrievedChunk]:
            return []

    assert engine._similar_enough(Plain(), QUESTION, "r") == []
    assert engine._similar_enough(Reranking(Hybrid([BIG_TECH], Embedder(broken=True))), QUESTION, "r") == []
    assert engine._similar_enough(Reranking(Hybrid([], Embedder())), QUESTION, "r") == []


def test_the_floor_is_the_measured_value() -> None:
    assert engine.SIMILARITY_FLOOR == 0.55 and engine.SIMILAR_KEEP == 3
