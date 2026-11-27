"""Ingestion shows up in LangSmith: one run per file with load, chunk and embed steps (a fake client)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from langsmith import tracing_context

from app.chatbot.ingest.pipeline import ingest_file
from app.chatbot.vectordb.chunking import get_chunker
from tests.chatbot.fakes import HashEmbedder, ListStore


def _ingest(path: Path, client: MagicMock) -> int:
    with tracing_context(enabled=True, client=client):
        return ingest_file(path, chunker=get_chunker("auto", 400, 50), embedder=HashEmbedder(), store=ListStore())


def _runs(client: MagicMock) -> dict[str, dict]:
    return {call.kwargs["name"]: call.kwargs for call in client.create_run.call_args_list}


def test_ingest_creates_one_run_per_step(tmp_path: Path) -> None:
    path = tmp_path / "guide.md"
    path.write_text("# Guide\n\n## Leave\n\n24 days.\n\n## Pay\n\nMonthly.")
    client = MagicMock()
    count = _ingest(path, client)
    runs = _runs(client)
    assert set(runs) == {"ingest_file", "load_document", "chunk_document", "embed_chunks"}
    assert runs["ingest_file"]["inputs"] == {"file": "guide.md"}  # the file name only, not the big objects
    assert runs["embed_chunks"]["inputs"] == {"chunks": count}
    assert all(run["parent_run_id"] is not None for name, run in runs.items() if name != "ingest_file")


def test_chunk_run_records_the_strategy_and_file_type(tmp_path: Path) -> None:
    path = tmp_path / "rows.csv"
    path.write_text("name,role\nAda,Engineer\nBo,Designer\n")
    client = MagicMock()
    _ingest(path, client)
    metadata = {}
    for call in client.update_run.call_args_list:
        metadata.update(call.kwargs["extra"]["metadata"])
    assert metadata["strategy"] == "paragraph" and metadata["file_type"] == ".csv"


def test_a_broken_file_is_recorded_as_an_error(tmp_path: Path) -> None:
    path = tmp_path / "broken.json"
    path.write_text("{oops")
    client = MagicMock()
    with pytest.raises(ValueError):
        _ingest(path, client)
    errors = [call.kwargs["error"] for call in client.update_run.call_args_list if call.kwargs.get("error")]
    assert errors and "broken.json" in errors[0]
