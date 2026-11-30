"""Task T5: report ingestion (app/kb/ingest.py)."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

import pytest

from app.chatbot.config import PROJECT_ROOT
from app.chatbot.kb.ingest import (
    build_section_chunks,
    delete_report,
    ingest_report,
    replace_section,
    report_chunk_count,
    report_chunker,
)
from app.chatbot.kb.registry import ReportRegistry
from app.chatbot.kb.schema import Report, ReportValidationError, cited_source_ids, parse_report
from app.chatbot.vectordb.chunking import RecursiveChunker, get_chunker
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import ChromaVectorStore, JsonVectorStore
from tests.chatbot.fakes import HashEmbedder

FIXTURES = PROJECT_ROOT / "eval" / "fixtures" / "reports"
METADATA_KEYS = {
    "kind", "report_id", "report_title", "section_id", "section_title", "section_index", "source_ids",
    "source_urls", "source_titles", "unknown_source_ids", "inherited_sources", "ingested_at",
}


def _fixture(name: str) -> Report:
    return parse_report(json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8")))


class RecordingEmbedder(HashEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.texts.extend(texts)
        return super().embed_documents(texts)


class BrokenEmbedder(HashEmbedder):
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("embedding service down")


@pytest.fixture()
def store(tmp_path: Path) -> JsonVectorStore:
    return JsonVectorStore(tmp_path / "store")


def _snapshot(store: JsonVectorStore, report_id: str, section_id: str) -> dict[str, str]:
    return {c.id: c.text for c in store.all_chunks({"report_id": report_id, "section_id": section_id})}


def test_ingest_stores_every_section_with_full_metadata(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w")
    result = ingest_report(report, embedder=HashEmbedder(), store=store)
    assert result.chunks == report_chunk_count(report.report_id, store) > 0
    assert result.sections == 5 and result.replaced_sections == 0
    chunks = store.all_chunks({"report_id": report.report_id})
    assert {c.metadata["section_id"] for c in chunks} == {"s1", "s2", "s3", "s4", "s5"}
    sources = report.source_by_id()
    for chunk in chunks:
        assert set(chunk.metadata) == METADATA_KEYS
        assert chunk.doc_id == f"{report.report_id}:{chunk.metadata['section_id']}"
        assert chunk.source.startswith("Section ")
        own = cited_source_ids(chunk.text)
        if own:
            assert chunk.metadata["source_urls"] == [sources[i].url for i in own]
        assert chunk.metadata["source_urls"], "every chunk of this report carries a source"


def test_ingesting_twice_gives_no_duplicates(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w")
    first = ingest_report(report, embedder=HashEmbedder(), store=store)
    second = ingest_report(report, embedder=HashEmbedder(), store=store)
    assert first.chunks == second.chunks == report_chunk_count(report.report_id, store)
    assert second.replaced_sections == 5


def test_reingest_drops_sections_that_were_removed(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w")
    ingest_report(report, embedder=HashEmbedder(), store=store)
    smaller = report.model_copy(update={"sections": report.sections[:2]})
    ingest_report(smaller, embedder=HashEmbedder(), store=store)
    assert {c.metadata["section_id"] for c in store.all_chunks({"report_id": report.report_id})} == {"s1", "s2"}


def test_replace_section_touches_only_that_section(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w")
    ingest_report(report, embedder=HashEmbedder(), store=store)
    before = {sid: _snapshot(store, report.report_id, sid) for sid in ("s1", "s2", "s4", "s5")}
    edited = report.model_copy(deep=True)
    edited.sections[2].text = "The subsidy was raised to 20,000 rupees [3]."
    result = replace_section(edited, "s3", embedder=HashEmbedder(), store=store)
    assert result.replaced_sections == 1
    for sid, chunks in before.items():
        assert _snapshot(store, report.report_id, sid) == chunks
    assert list(_snapshot(store, report.report_id, "s3").values()) == ["The subsidy was raised to 20,000 rupees [3]."]


def test_replace_section_adds_a_new_section(store: JsonVectorStore, tmp_path: Path) -> None:
    registry = ReportRegistry(tmp_path / "reports")
    report = _fixture("synthetic-ev-2w")
    ingest_report(report, embedder=HashEmbedder(), store=store, registry=registry)
    grown = report.model_copy(deep=True)
    grown.sections.append(grown.sections[0].model_copy(update={"section_id": "s6", "index": 6, "title": "New"}))
    result = replace_section(grown, "s6", embedder=HashEmbedder(), store=store, registry=registry)
    assert result.replaced_sections == 0
    assert store.count({"report_id": report.report_id, "section_id": "s6"}) == result.chunks
    assert registry.record(report.report_id).chunk_count == report_chunk_count(report.report_id, store)


def test_replace_section_unknown_section_is_refused(store: JsonVectorStore) -> None:
    with pytest.raises(ReportValidationError):
        replace_section(_fixture("synthetic-ev-2w"), "s99", embedder=HashEmbedder(), store=store)


def test_delete_report_removes_chunks_and_registry_entry(store: JsonVectorStore, tmp_path: Path) -> None:
    registry = ReportRegistry(tmp_path / "reports")
    a, b = _fixture("synthetic-ev-2w"), _fixture("synthetic-ai-coding")
    ingest_report(a, embedder=HashEmbedder(), store=store, registry=registry)
    ingest_report(b, embedder=HashEmbedder(), store=store, registry=registry)
    removed = delete_report(a.report_id, store=store, registry=registry)
    assert removed > 0 and report_chunk_count(a.report_id, store) == 0
    assert not registry.exists(a.report_id) and registry.exists(b.report_id)
    assert report_chunk_count(b.report_id, store) > 0
    assert delete_report("never-existed", store=store, registry=registry) == 0


def test_registry_status_is_updated(store: JsonVectorStore, tmp_path: Path) -> None:
    registry = ReportRegistry(tmp_path / "reports")
    report = _fixture("synthetic-remote-work")
    result = ingest_report(report, embedder=HashEmbedder(), store=store, registry=registry)
    record = registry.record(report.report_id)
    assert record.chunk_count == result.chunks and record.ingested_at


@pytest.mark.parametrize("operation", ["ingest", "replace"])
def test_a_failing_embedder_leaves_the_old_copy_intact(store: JsonVectorStore, operation: str) -> None:
    report = _fixture("synthetic-ev-2w")
    ingest_report(report, embedder=HashEmbedder(), store=store)
    before = {c.id: c.text for c in store.all_chunks({"report_id": report.report_id})}
    with pytest.raises(RuntimeError):
        if operation == "ingest":
            ingest_report(report, embedder=BrokenEmbedder(), store=store)
        else:
            replace_section(report, "s2", embedder=BrokenEmbedder(), store=store)
    assert {c.id: c.text for c in store.all_chunks({"report_id": report.report_id})} == before


def test_an_invalid_report_stores_nothing(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w").model_copy(deep=True)
    report.sections[0].text = ""
    with pytest.raises(ReportValidationError):
        ingest_report(report, embedder=HashEmbedder(), store=store)
    assert store.count() == 0


def test_a_marker_for_a_missing_source_is_recorded_not_fatal(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-ev-2w").model_copy(deep=True)
    report.sections[0].text = "A claim with a missing source [9]. A claim with a real one [1]."
    ingest_report(report, embedder=HashEmbedder(), store=store)
    chunk = store.all_chunks({"report_id": report.report_id, "section_id": "s1"})[0]
    assert chunk.metadata["unknown_source_ids"] == [9]
    assert chunk.metadata["source_ids"] == [1]


def test_no_information_section_has_no_sources_and_no_error(store: JsonVectorStore) -> None:
    report = _fixture("synthetic-remote-work")
    ingest_report(report, embedder=HashEmbedder(), store=store)
    chunks = store.all_chunks({"report_id": report.report_id, "section_id": "s5"})
    assert [c.text for c in chunks] == ["No reliable information found for this section."]
    assert chunks[0].metadata["source_urls"] == [] and chunks[0].metadata["inherited_sources"] is False


def _long_paragraph_report() -> Report:
    paragraph = (
        "Sales grew 44 percent in 2025 [1]. Demand stayed strong all year in every region of the country. "
        "Dealers opened many new showrooms in smaller towns to meet it. Prices for buyers fell slowly over time. "
        "The subsidy covered removable batteries only [2]."
    )
    return parse_report(
        {
            "report_id": "long",
            "title": "Long paragraph",
            "sections": [
                {"section_id": "s1", "index": 1, "title": "Market", "text": paragraph},
                {
                    "section_id": "s2", "index": 2, "title": "Two paragraphs",
                    "text": "A cited fact [1].\n\nA connecting paragraph with no claim and no marker at all.",
                },
            ],
            "sources": [
                {"id": 1, "url": "https://example.com/one", "title": "One"},
                {"id": 2, "url": "https://example.com/two", "title": "Two"},
            ],
        }
    )


def test_split_paragraph_pieces_inherit_sources_from_the_same_paragraph() -> None:
    report = _long_paragraph_report()
    chunks = build_section_chunks(report, report.sections[0], get_chunker("recursive", 120, 0), "now")
    assert len(chunks) >= 3, "the paragraph must actually be split for this test to mean anything"
    assert all(c.metadata["source_urls"] for c in chunks), "every fact-bearing piece keeps a source"
    assert any(c.metadata["inherited_sources"] for c in chunks)
    assert all(not c.metadata["inherited_sources"] for c in chunks if cited_source_ids(c.text))


def test_inheritance_never_crosses_a_paragraph_break() -> None:
    report = _long_paragraph_report()
    chunks = build_section_chunks(report, report.sections[1], get_chunker("recursive", 60, 0), "now")
    connecting = [c for c in chunks if "connecting paragraph" in c.text]
    assert connecting and connecting[0].metadata["source_urls"] == []
    assert connecting[0].metadata["inherited_sources"] is False


def test_the_default_report_chunker_keeps_sentences_whole() -> None:
    chunker = report_chunker()
    assert isinstance(chunker, RecursiveChunker)
    report = _long_paragraph_report()
    small = get_chunker("recursive", 120, 0)
    for chunk in build_section_chunks(report, report.sections[0], small, "now"):
        assert re.search(r"[.!?]$", chunk.text), f"cut mid-sentence: {chunk.text!r}"


def test_embedded_text_has_the_section_title_but_stored_text_does_not(store: JsonVectorStore) -> None:
    embedder = RecordingEmbedder()
    report = _fixture("synthetic-ev-2w")
    ingest_report(report, embedder=embedder, store=store)
    assert all(text.split(": ", 1)[0] in {s.title for s in report.sections} for text in embedder.texts)
    assert all(not c.text.startswith(c.metadata["section_title"] + ":") for c in store.all_chunks())


def test_two_reports_stay_separate_and_searchable_by_report(store: JsonVectorStore) -> None:
    ev, coding = _fixture("synthetic-ev-2w"), _fixture("synthetic-ai-coding")
    ingest_report(ev, embedder=HashEmbedder(), store=store)
    ingest_report(coding, embedder=HashEmbedder(), store=store)
    retriever = VectorRetriever(store, HashEmbedder(), k=4)
    hits = retriever.retrieve("Python teams adoption", filters={"report_id": ev.report_id})
    assert hits and {h.chunk.metadata["report_id"] for h in hits} == {ev.report_id}
    top = retriever.retrieve("Python teams adoption", filters={"report_id": coding.report_id})[0]
    assert top.chunk.metadata["section_id"] == "s1" and top.chunk.metadata["source_urls"]


def test_works_with_chroma_too(tmp_path: Path) -> None:
    chroma = ChromaVectorStore(tmp_path / "chroma")
    report = _fixture("synthetic-ai-coding")
    result = ingest_report(report, embedder=HashEmbedder(), store=chroma)
    assert report_chunk_count(report.report_id, chroma) == result.chunks
    replace_section(report, "s2", embedder=HashEmbedder(), store=chroma)
    assert report_chunk_count(report.report_id, chroma) == result.chunks
    assert delete_report(report.report_id, store=chroma) == result.chunks


def test_parallel_ingests_of_different_reports(store: JsonVectorStore) -> None:
    reports = [_fixture(n) for n in ("synthetic-ev-2w", "synthetic-ai-coding", "synthetic-remote-work")]
    errors: list[BaseException] = []

    def work(report: Report) -> None:
        try:
            for _ in range(3):
                ingest_report(report, embedder=HashEmbedder(), store=store)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(r,)) for r in reports]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    counts: dict[str, Any] = {r.report_id: report_chunk_count(r.report_id, store) for r in reports}
    assert all(counts.values()) and store.count() == sum(counts.values())
