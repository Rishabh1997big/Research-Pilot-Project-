"""`uv run python -m app.ingest` — index every file in DOCUMENTS_DIR.  Add `--prune` to also forget deleted files."""

from __future__ import annotations

import argparse
import logging

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import ingest_directory_report, prune_directory
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.embeddings import get_embedder
from app.chatbot.vectordb.store import get_vector_store


def main() -> None:
    parser = argparse.ArgumentParser(description="Index every file in the documents folder.")
    parser.add_argument("--prune", action="store_true", help="also remove indexed files that no longer exist on disk")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")  # show the ingestion diary
    settings = get_settings()
    store = get_vector_store()
    report = ingest_directory_report(
        settings.documents_dir, chunker=get_chunker(), embedder=get_embedder(), store=store
    )
    print(f"Indexed {report.chunks} chunks from {len(report.indexed)} files in {settings.documents_dir}")
    for name, reason in report.failed.items():
        print(f"  SKIPPED {name}: {reason}")
    if args.prune:
        removed = prune_directory(settings.documents_dir, store=store)
        print(f"Pruned {removed} document(s) whose file no longer exists")


if __name__ == "__main__":
    main()
