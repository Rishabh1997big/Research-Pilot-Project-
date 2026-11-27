"""`prune_directory` forgets documents whose file was deleted, and keeps the rest."""

from __future__ import annotations

from pathlib import Path

from app.chatbot.ingest.pipeline import ingest_directory, prune_directory
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import HashEmbedder


def _setup(tmp_path: Path) -> tuple[Path, JsonVectorStore]:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "keep.md").write_text("# Keep\n\nThis file stays.")
    (docs / "gone.md").write_text("# Gone\n\nThis file will be deleted.")
    store = JsonVectorStore(tmp_path / "store")
    ingest_directory(docs, chunker=get_chunker("paragraph", 400, 0), embedder=HashEmbedder(), store=store)
    return docs, store


def test_prune_removes_chunks_of_deleted_files(tmp_path: Path) -> None:
    docs, store = _setup(tmp_path)
    (docs / "gone.md").unlink()
    assert prune_directory(docs, store=store) == 1
    assert {c.source for c in store.all_chunks()} == {"keep.md"}


def test_prune_does_nothing_when_all_files_exist(tmp_path: Path) -> None:
    docs, store = _setup(tmp_path)
    before = store.count()
    assert prune_directory(docs, store=store) == 0
    assert store.count() == before
