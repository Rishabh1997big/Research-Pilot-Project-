"""Phase 3: hybrid search = vector search + keyword search, merged. No model is needed for these tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from langsmith import tracing_context

from app.chatbot.config import get_settings
from app.chatbot.models import RetrievedChunk
from app.chatbot.vectordb.hybrid import HybridRetriever, KeywordIndex, fuse, with_hybrid
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import STORES
from tests.chatbot.fakes import HashEmbedder, ListStore, make_chunk

TEXTS = [
    "Call extension 4410 when the printer jams.",
    "Annual leave is 24 days for full-time employees.",
    "Expense claims are due within 30 days.",
    "The on-call stipend is 200 USD per shift.",
]


def _chunks() -> list[Any]:
    return [make_chunk(t, position=i) for i, t in enumerate(TEXTS)]


def _hits(*ids: str) -> list[RetrievedChunk]:
    return [RetrievedChunk(chunk=make_chunk(name, doc_id=name), score=1.0) for name in ids]


def test_keyword_index_finds_an_exact_term_and_ignores_non_matches() -> None:
    index = KeywordIndex(_chunks())
    hits = index.search("extension 4410", 3)
    assert hits[0].chunk.text == TEXTS[0]
    assert len(hits) == 1  # the other chunks share no word, so they are not matches
    assert index.search("zzz nothing", 3) == [] and index.search("", 3) == [] and index.search("leave", 0) == []
    assert KeywordIndex([]).search("anything", 3) == []


def test_keyword_index_is_case_and_punctuation_blind() -> None:
    assert KeywordIndex(_chunks()).search("EXTENSION 4410!!", 1)[0].chunk.text == TEXTS[0]


def test_fuse_rewards_chunks_that_both_lists_like() -> None:
    merged = fuse([_hits("a", "b", "c"), _hits("c", "d")], k=4)
    assert [h.chunk.text for h in merged][0] == "c"  # high in both lists beats first in only one
    assert {h.chunk.text for h in merged} == {"a", "b", "c", "d"}
    assert len(fuse([_hits("a", "b", "c")], k=2)) == 2 and fuse([], k=3) == []
    assert all(h.score > 0 for h in merged)


def _retriever(store: Any) -> VectorRetriever:
    embedder = HashEmbedder()
    chunks = _chunks()
    store.add(chunks, embedder.embed_documents([c.text for c in chunks]))
    return VectorRetriever(store, embedder, k=4)


@pytest.fixture(params=sorted(STORES))
def real_store(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    return STORES[request.param](tmp_path)


def test_hybrid_finds_an_exact_term_with_either_store(real_store: Any) -> None:
    hybrid = HybridRetriever(_retriever(real_store), candidates=4)
    hits = hybrid.retrieve("4410", k=2)
    assert hits[0].chunk.text == TEXTS[0] and len(hits) <= 2


def test_the_keyword_index_follows_changes_to_the_store(real_store: Any) -> None:
    hybrid = HybridRetriever(_retriever(real_store), candidates=4)
    assert hybrid.retrieve("zebra", k=3)[0].chunk.text != "A zebra crossing is a safe place to cross."
    new = make_chunk("A zebra crossing is a safe place to cross.", position=9, doc_id="doc-new")
    real_store.add([new], HashEmbedder().embed_documents([new.text]))
    found = [h.chunk.id for h in hybrid.retrieve("zebra", k=3)]
    assert new.id in found  # a document indexed later is searchable at once (it may tie with the top vector hit)
    real_store.delete_document("doc-new")
    assert all(h.chunk.id != new.id for h in hybrid.retrieve("zebra", k=3))  # and gone once deleted


def test_a_store_that_cannot_list_its_chunks_still_works() -> None:
    hybrid = HybridRetriever(_retriever(ListStore()), candidates=4)  # the test fake has no all_chunks()
    hits = hybrid.retrieve("annual leave days", k=2)
    assert hits and hits[0].chunk.text == TEXTS[1]


def test_blank_question_and_zero_k_return_nothing() -> None:
    hybrid = HybridRetriever(_retriever(ListStore()), candidates=4)
    assert hybrid.retrieve("   ") == [] and hybrid.retrieve("leave", k=0) == []


def test_keyword_search_is_traced_with_ids_only(tmp_path: Path) -> None:
    hybrid = HybridRetriever(_retriever(STORES["json"](tmp_path)), candidates=4)
    client = MagicMock()
    with tracing_context(enabled=True, client=client):
        hybrid.retrieve("extension 4410", k=2)
    run = next(c.kwargs for c in client.create_run.call_args_list if c.kwargs["name"] == "keyword_search")
    assert run["inputs"] == {"k": 4}
    outputs = next(
        c.kwargs["outputs"] for c in client.update_run.call_args_list if c.kwargs.get("outputs", {}).get("ids")
    )
    assert outputs["results"] == 1 and "printer" not in str(outputs)  # no chunk text in the trace


@pytest.fixture
def hybrid_setting(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    def use(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("HYBRID_SEARCH", raising=False)
        else:
            monkeypatch.setenv("HYBRID_SEARCH", value)
        get_settings.cache_clear()

    yield use
    get_settings.cache_clear()


def test_with_hybrid_follows_the_setting(tmp_path: Path, hybrid_setting: Any) -> None:
    plain = _retriever(STORES["json"](tmp_path))
    hybrid_setting("false")
    assert with_hybrid(plain) is plain
    hybrid_setting("true")
    assert isinstance(with_hybrid(plain), HybridRetriever)
    hybrid_setting(None)  # the default is on
    wrapped = with_hybrid(plain)
    assert isinstance(wrapped, HybridRetriever) and wrapped.inner is plain
    assert with_hybrid(None) is None


def test_only_a_vector_retriever_is_wrapped(hybrid_setting: Any) -> None:
    class Other:
        def retrieve(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
            return []

    hybrid_setting("true")
    other = Other()
    assert with_hybrid(other) is other  # type: ignore[arg-type]
