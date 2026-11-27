import copy
import hashlib
import json
from pathlib import Path

import chromadb
import pytest
from chromadb.config import Settings as ChromaSettings
from pydantic import ValidationError

from app.kb.ingest import CHUNK_CHARS, chunk_report, collection_name, ingest_report, search_report, split_draft

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "sample_report.json").read_text(encoding="utf-8"))


class FakeEmbedder:
    """Bag-of-words vectors: texts that share words are close. No model download."""

    DIM = 64

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * self.DIM
        for word in text.lower().split():
            word = word.strip(".,:;[]()?")
            if len(word) > 3:
                vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.DIM] += 1.0
        return vector if any(vector) else [1.0] + [0.0] * (self.DIM - 1)

    def embed_passages(self, texts):
        self.passages = getattr(self, "passages", 0) + len(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, question):
        return self._vector(question)


@pytest.fixture
def client():
    return chromadb.EphemeralClient(settings=ChromaSettings(anonymized_telemetry=False, allow_reset=True))


@pytest.fixture
def report(request) -> dict:
    """The sample report with a report_id of its own: the ephemeral client is shared in a process."""
    data = copy.deepcopy(SAMPLE)
    data["report_id"] = f"test-{request.node.name}"[:64]
    return data


def section(report: dict, section_id: str) -> dict:
    return next(s for s in report["sections"] if s["section_id"] == section_id)


# ---- chunking ----


def test_chunks_follow_sections_and_carry_their_metadata(report):
    chunks = chunk_report(report)

    first = chunks[0]
    assert first["id"] == "s1-0"
    assert first["text"].startswith("Market size and growth\n")  # the section title is part of the embedded text
    assert first["metadata"] == {
        "section_id": "s1",
        "section_title": "Market size and growth",
        "section_index": 1,
        "chunk_index": 0,
        "source_ids": [1, 2],  # s1's two short paragraphs fit in one chunk
        "urls": ["https://example.org/sample/qcom-orders", "https://example.org/sample/dark-stores"],
    }


def test_a_chunk_lists_only_the_sources_it_cites(report):
    cited = " ".join(f"Gig workers in the sample city {n} receive welfare payments [4]." for n in range(14))
    section(report, "s3")["text"] = f"{cited}\n\nThe sample report found no national rule on delivery times."

    chunks = {c["id"]: c for c in chunk_report(report, ["s3"])}

    assert chunks["s3-0"]["metadata"]["source_ids"] == [4]
    assert "source_ids" not in chunks["s3-1"]["metadata"]  # no citation: no source keys


def test_markers_without_a_source_are_not_listed(report):
    section(report, "s3")["text"] = "A claim with a dangling marker [9]."

    assert "source_ids" not in chunk_report(report, ["s3"])[0]["metadata"]


def test_no_chunk_crosses_a_section_or_exceeds_the_size_limit(report):
    chunks = chunk_report(report)

    for chunk in chunks:
        body = chunk["text"].split("\n", 1)[1]
        assert len(body) <= CHUNK_CHARS
        assert chunk["metadata"]["section_title"] == chunk["text"].split("\n", 1)[0]
    assert len([c for c in chunks if c["metadata"]["section_id"] == "s2"]) >= 2  # the long paragraph was split


def test_sections_are_chunked_in_index_order(report):
    report["sections"].reverse()

    assert [c["metadata"]["section_index"] for c in chunk_report(report)] == sorted(
        c["metadata"]["section_index"] for c in chunk_report(report)
    )


def test_split_draft_keeps_whole_paragraphs_together_when_they_fit():
    draft = "First paragraph.\n\nSecond paragraph.\n\n\nThird   paragraph\nwith a line break."

    assert split_draft(draft) == ["First paragraph.\n\nSecond paragraph.\n\nThird paragraph with a line break."]


def test_split_draft_splits_a_long_paragraph_at_sentence_ends():
    paragraph = " ".join(f"Sentence number {n} about dark stores." for n in range(60))

    pieces = split_draft(paragraph, max_chars=300)

    assert all(len(p) <= 300 and p.endswith(".") for p in pieces)
    assert " ".join(pieces) == paragraph


def test_only_the_requested_sections_are_chunked(report):
    assert {c["metadata"]["section_id"] for c in chunk_report(report, ["s2"])} == {"s2"}


def test_a_report_that_breaks_the_contract_is_rejected(report):
    section(report, "s3")["text"] = ""
    with pytest.raises(ValidationError):
        chunk_report(report)

    report = copy.deepcopy(SAMPLE)
    report["report_id"] = "bad id!"
    with pytest.raises(ValidationError):
        chunk_report(report)


def test_unknown_keys_are_ignored(report):
    report["metrics"] = {"llm_calls": 3}
    report["sections"][0]["content_hash"] = "abc"
    report["sources"][0]["accessed_at"] = "2026-12-01"

    assert chunk_report(report)


def test_collection_names_are_valid_for_chroma():
    assert collection_name("run 42 / Quick commerce!") == "report-run-42-Quick-commerce"
    assert collection_name("???") == "report-unnamed"
    long_a, long_b = "x" * 60 + "aaaa", "x" * 60 + "bbbb"
    assert len(collection_name(long_a)) <= 63
    assert collection_name(long_a) != collection_name(long_b)  # the contract allows 64-character ids


# ---- storing and searching ----


def test_ingest_stores_every_chunk_and_search_finds_the_right_section(client, report):
    embedder = FakeEmbedder()

    stored = ingest_report(report, client=client, embedder=embedder)
    hits = search_report(report["report_id"], "What is a dark store warehouse?", k=2, client=client, embedder=embedder)

    assert stored == len(chunk_report(report))
    assert hits[0]["metadata"]["section_id"] == "s2"
    assert "dark stores" in hits[0]["text"]
    assert hits[0]["distance"] <= hits[1]["distance"]


def test_redelivering_the_report_replaces_a_changed_section(client, report):
    embedder = FakeEmbedder()
    ingest_report(report, client=client, embedder=embedder)
    section(report, "s3")["text"] = "A new national code for gig workers was proposed in the sample [4]."

    stored = ingest_report(report, section_ids=["s3"], client=client, embedder=embedder)

    collection = client.get_collection(collection_name(report["report_id"]))
    s3 = collection.get(where={"section_id": "s3"})["documents"]
    assert stored == 1 and len(s3) == 1 and "new national code" in s3[0]
    assert collection.get(where={"section_id": "s1"})["ids"] == ["s1-0"]  # untouched


def test_a_full_ingest_removes_sections_that_left_the_report(client, report):
    embedder = FakeEmbedder()
    ingest_report(report, client=client, embedder=embedder)
    report["sections"] = [s for s in report["sections"] if s["section_id"] != "s3"]

    ingest_report(report, client=client, embedder=embedder)

    collection = client.get_collection(collection_name(report["report_id"]))
    assert collection.get(where={"section_id": "s3"})["ids"] == []


def test_sources_can_be_filtered(client, report):
    ingest_report(report, client=client, embedder=FakeEmbedder())

    ids = client.get_collection(collection_name(report["report_id"])).get(where={"source_ids": {"$contains": 4}})["ids"]

    assert ids == ["s3-0"]


def test_search_on_an_empty_report_returns_nothing(client):
    assert search_report("never-ingested", "anything", client=client, embedder=FakeEmbedder()) == []
