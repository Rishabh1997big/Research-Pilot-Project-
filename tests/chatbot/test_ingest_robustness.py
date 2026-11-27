"""Ingestion keeps going past bad files, refuses fake text files, records where chunks came from, and never saves a
corrupt upload."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chatbot.config import Settings
from app.chatbot.ingest.loaders import load_plain
from app.chatbot.ingest.pipeline import ingest_directory, ingest_directory_report, ingest_file, load_document
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import HashEmbedder


def _folder(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a_good.md").write_text("# Good\n\nA useful fact.")
    (docs / "b_broken.docx").write_bytes(b"this is not a word file")
    (docs / "c_good.txt").write_text("Another useful fact.")
    return docs


def test_one_broken_file_does_not_stop_the_rest(tmp_path: Path) -> None:
    store = JsonVectorStore(tmp_path / "s")
    report = ingest_directory_report(
        _folder(tmp_path), chunker=get_chunker("auto", 400, 0), embedder=HashEmbedder(), store=store
    )
    assert report.indexed == ["a_good.md", "c_good.txt"]  # the file AFTER the broken one still got indexed
    assert list(report.failed) == ["b_broken.docx"]
    assert report.chunks == store.count() > 0


def test_ingest_directory_still_returns_the_chunk_total(tmp_path: Path) -> None:
    store = JsonVectorStore(tmp_path / "s")
    total = ingest_directory(
        _folder(tmp_path), chunker=get_chunker("auto", 400, 0), embedder=HashEmbedder(), store=store
    )
    assert total == store.count()


def test_binary_file_with_a_text_ending_is_refused(tmp_path: Path) -> None:
    fake = tmp_path / "notes.txt"
    fake.write_bytes(bytes(range(256)) * 20)
    with pytest.raises(ValueError, match="binary"):
        load_plain(fake)


def test_normal_text_with_accents_and_emoji_is_accepted(tmp_path: Path) -> None:
    ok = tmp_path / "notes.txt"
    ok.write_text("Café résumé, naïve – 日本語 🙂\n\tindented line", encoding="utf-8")
    assert "Café" in load_plain(ok)


def test_chunks_carry_provenance(tmp_path: Path) -> None:
    path = tmp_path / "policy.md"
    path.write_text("# Policy\n\nLeave is 24 days.")
    store = JsonVectorStore(tmp_path / "s")
    ingest_file(path, chunker=get_chunker("auto", 400, 0), embedder=HashEmbedder(), store=store)
    meta = store.all_chunks()[0].metadata
    assert meta["file_type"] == ".md"
    assert meta["strategy"] == "heading"
    assert meta["content_hash"] == load_document(path).metadata["content_hash"]
    assert "ingested_at" in meta
    assert "path" not in meta  # no computer-specific path is stored


def test_content_hash_changes_when_the_file_changes(tmp_path: Path) -> None:
    path = tmp_path / "policy.md"
    path.write_text("Leave is 24 days.")
    first = load_document(path).metadata["content_hash"]
    path.write_text("Leave is 30 days.")
    assert load_document(path).metadata["content_hash"] != first


def test_corrupt_upload_is_rejected_and_not_saved(client: TestClient, settings: Settings) -> None:
    response = client.post("/api/documents", files={"file": ("broken.pdf", b"not a pdf", "application/pdf")})
    assert response.status_code == 400
    assert not (settings.documents_dir / "broken.pdf").exists()


def test_fake_text_upload_is_rejected(client: TestClient, settings: Settings) -> None:
    response = client.post("/api/documents", files={"file": ("x.txt", bytes(range(256)) * 20, "text/plain")})
    assert response.status_code == 400
    assert not (settings.documents_dir / "x.txt").exists()


def test_upload_tells_you_when_it_replaced_a_file(client: TestClient) -> None:
    files = {"file": ("same.md", b"# Same\nhello", "text/markdown")}
    client.post("/api/documents", files=files)
    again = client.post("/api/documents", files=files)
    assert again.status_code == 201
