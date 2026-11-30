"""Task T3: metadata filters in every vector store (JSON, Chroma, the test fake, and the traced wrapper)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.chatbot.models import Chunk
from app.chatbot.vectordb.store import ChromaVectorStore, JsonVectorStore, TracedVectorStore, check_filters
from tests.chatbot.fakes import HashEmbedder, ListStore

EMBED = HashEmbedder()

StoreFactory = Callable[[Path], Any]
FACTORIES: dict[str, StoreFactory] = {
    "json": JsonVectorStore,
    "chroma": ChromaVectorStore,
    "list": lambda _path: ListStore(),
    "traced-json": lambda path: TracedVectorStore(JsonVectorStore(path)),
}


def _chunk(report: str, section: str, position: int, text: str) -> Chunk:
    doc_id = f"{report}:{section}"
    return Chunk(
        id=f"{doc_id}:{position}",
        doc_id=doc_id,
        text=text,
        source=f"Section {section}",
        position=position,
        metadata={"kind": "report", "report_id": report, "section_id": section, "source_urls": ["https://example.com"]},
    )


def _fill(store: Any) -> None:
    chunks = [
        _chunk("A", "s1", 0, "electric scooter sales grew fast"),
        _chunk("A", "s1", 1, "battery prices fell"),
        _chunk("A", "s2", 0, "subsidy policy for scooters"),
        _chunk("B", "s1", 0, "electric scooter sales grew fast in another country"),
        _chunk("B", "s2", 0, "remote work productivity"),
        _chunk("B", "s3", 0, "office costs"),
    ]
    plain = Chunk(id="doc:0", doc_id="doc", text="electric scooter leave policy", source="handbook.md", position=0)
    chunks.append(plain)  # an ordinary company document: no report_id at all
    store.add(chunks, EMBED.embed_documents([c.text for c in chunks]))


@pytest.fixture(params=list(FACTORIES))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    s = FACTORIES[request.param](tmp_path / request.param)
    _fill(s)
    return s


def test_search_only_returns_the_chosen_report(store: Any) -> None:
    query = EMBED.embed_query("electric scooter sales grew fast in another country")
    hits = store.search(query, 10, filters={"report_id": "A"})
    assert hits and {h.chunk.metadata["report_id"] for h in hits} == {"A"}
    assert all(a.score >= b.score for a, b in zip(hits, hits[1:], strict=False))


def test_two_keys_narrow_to_one_section(store: Any) -> None:
    hits = store.search(EMBED.embed_query("scooter"), 10, filters={"report_id": "A", "section_id": "s1"})
    assert {h.chunk.id for h in hits} == {"A:s1:0", "A:s1:1"}


def test_doc_id_and_source_filters(store: Any) -> None:
    assert {h.chunk.id for h in store.search(EMBED.embed_query("x"), 10, filters={"doc_id": "B:s2"})} == {"B:s2:0"}
    assert [h.chunk.id for h in store.search(EMBED.embed_query("x"), 10, filters={"source": "handbook.md"})] == [
        "doc:0"
    ]


def test_no_filter_behaves_exactly_as_before(store: Any) -> None:
    query = EMBED.embed_query("electric scooter")
    assert [h.chunk.id for h in store.search(query, 7)] == [h.chunk.id for h in store.search(query, 7, filters={})]
    assert len(store.search(query, 50)) == 7


def test_a_report_filter_never_returns_ordinary_documents(store: Any) -> None:
    hits = store.search(EMBED.embed_query("electric scooter leave policy"), 10, filters={"report_id": "A"})
    assert "doc:0" not in {h.chunk.id for h in hits}


def test_filter_matching_nothing_returns_empty(store: Any) -> None:
    assert store.search(EMBED.embed_query("scooter"), 5, filters={"report_id": "nope"}) == []
    assert store.count({"report_id": "nope"}) == 0


def test_counts(store: Any) -> None:
    assert store.count() == 7
    assert store.count({"report_id": "A"}) == 3
    assert store.count({"report_id": "B", "section_id": "s3"}) == 1


def test_delete_where_removes_one_report_only(store: Any) -> None:
    assert store.delete_where({"report_id": "A"}) == 3
    assert store.count({"report_id": "A"}) == 0
    assert store.count({"report_id": "B"}) == 3 and store.count() == 4
    assert store.delete_where({"report_id": "A"}) == 0


def test_delete_document_removes_exactly_one_section(store: Any) -> None:
    assert store.delete_document("A:s1") == 2
    assert store.count({"report_id": "A"}) == 1


@pytest.mark.parametrize("bad", [{}, None])
def test_delete_where_refuses_an_empty_filter(store: Any, bad: Any) -> None:
    with pytest.raises(ValueError):
        store.delete_where(bad)
    assert store.count() == 7


@pytest.mark.parametrize("bad", [{"title": "x"}, {"report_id": 5}, {"metadata.report_id": "A"}])
def test_unknown_keys_and_non_text_values_are_rejected(store: Any, bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        store.search(EMBED.embed_query("x"), 3, filters=bad)


def test_k_zero_and_empty_store(tmp_path: Path) -> None:
    for name, factory in FACTORIES.items():
        empty = factory(tmp_path / f"empty-{name}")
        assert empty.search(EMBED.embed_query("x"), 3, filters={"report_id": "A"}) == []
        assert empty.count({"report_id": "A"}) == 0
    s = JsonVectorStore(tmp_path / "k0")
    _fill(s)
    assert s.search(EMBED.embed_query("x"), 0, filters={"report_id": "A"}) == []


def test_all_chunks_with_filter(tmp_path: Path) -> None:
    for name in ("json", "chroma", "traced-json"):
        s = FACTORIES[name](tmp_path / f"all-{name}")
        _fill(s)
        assert {c.id for c in s.all_chunks({"report_id": "B"})} == {"B:s1:0", "B:s2:0", "B:s3:0"}
        assert len(s.all_chunks()) == 7


def test_filters_survive_a_restart(tmp_path: Path) -> None:
    for name in ("json", "chroma"):
        path = tmp_path / f"restart-{name}"
        _fill(FACTORIES[name](path))
        reopened = FACTORIES[name](path)
        assert reopened.count({"report_id": "A"}) == 3
        hits = reopened.search(EMBED.embed_query("subsidy"), 3, filters={"report_id": "A", "section_id": "s2"})
        assert [h.chunk.id for h in hits] == ["A:s2:0"]


def test_reingesting_replaces_without_duplicates(store: Any) -> None:
    chunk = _chunk("A", "s1", 0, "electric scooter sales grew fast (updated)")
    store.add([chunk], EMBED.embed_documents([chunk.text]))
    assert store.count({"report_id": "A"}) == 3


def test_chunk_metadata_round_trips_unchanged(tmp_path: Path) -> None:
    s = ChromaVectorStore(tmp_path / "meta")
    _fill(s)
    hit = s.search(EMBED.embed_query("battery prices fell"), 1, filters={"report_id": "A"})[0]
    assert hit.chunk.metadata == {
        "kind": "report", "report_id": "A", "section_id": "s1", "source_urls": ["https://example.com"],
    }


def test_check_filters() -> None:
    assert check_filters(None) is None and check_filters({}) is None
    assert check_filters({"report_id": "A"}) == {"report_id": "A"}
