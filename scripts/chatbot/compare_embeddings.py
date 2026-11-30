"""Compare embedding models.  Run:  uv run python scripts/compare_embeddings.py

Same chunks (the "auto" strategy) and the same questions for every model, so the only thing that changes is the
embedding model. Models are downloaded on first use. Your real vector store is NOT touched.

Columns:
  hit@1  % of questions where the TOP result contains the answer     hit@k  same, for any of the top-k results
  MRR    average of 1/rank of the first correct result (1.0 = always first)
  dim    numbers per vector     secs   time to embed all chunks (after the model is loaded)
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import time
from dataclasses import dataclass

import numpy as np
from compare_chunking import QUESTIONS, SKIP_FILES, _norm, plain
from compare_samples import NEW_QUESTIONS, SAMPLES_DIR
from langchain_huggingface import HuggingFaceEmbeddings

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import load_document

BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


@dataclass
class Candidate:
    label: str
    model: str
    query_prefix: str = ""
    doc_prefix: str = ""


CANDIDATES = [
    Candidate("bge-small (current)", "BAAI/bge-small-en-v1.5"),
    Candidate("bge-small + query prefix", "BAAI/bge-small-en-v1.5", query_prefix=BGE_QUERY_PREFIX),
    Candidate("all-MiniLM-L6-v2", "sentence-transformers/all-MiniLM-L6-v2"),
    Candidate("gte-small", "thenlper/gte-small"),
    Candidate("e5-small-v2", "intfloat/e5-small-v2", query_prefix="query: ", doc_prefix="passage: "),
    Candidate("bge-base", "BAAI/bge-base-en-v1.5"),
    Candidate("bge-base + query prefix", "BAAI/bge-base-en-v1.5", query_prefix=BGE_QUERY_PREFIX),
]

_loaded: dict[str, HuggingFaceEmbeddings] = {}


def _embedder(model: str) -> HuggingFaceEmbeddings:
    if model not in _loaded:
        _loaded[model] = HuggingFaceEmbeddings(
            model=model, encode_kwargs={"normalize_embeddings": True, "batch_size": 32}
        )
    return _loaded[model]


def main() -> None:
    settings = get_settings()
    k = settings.top_k
    paths = [p for p in sorted(Path(settings.documents_dir).iterdir()) if p.suffix and p.name not in SKIP_FILES]
    docs = [load_document(p) for p in paths + sorted(SAMPLES_DIR.iterdir())]
    questions = QUESTIONS + NEW_QUESTIONS
    n = len(questions)
    print(f"{len(docs)} documents, {n} questions, top-k = {k}\n")

    for size, overlap in [(400, 50), (800, 100)]:
        items = plain("auto", size, overlap)(docs, None)  # type: ignore[arg-type]  # plain() never uses the embedder
        print(f"chunk size {size}, overlap {overlap}  ({len(items)} chunks)")
        header = f"{'model':<26}{'dim':>5}{'secs':>6}{'hit@1':>7}{'hit@k':>7}{'MRR':>6}"
        print(header)
        print("-" * len(header))
        for c in CANDIDATES:
            try:
                emb = _embedder(c.model)
            except Exception as exc:  # a model that cannot be downloaded must not stop the others
                print(f"{c.label:<26} skipped: {type(exc).__name__}: {str(exc)[:60]}")
                continue
            start = time.perf_counter()
            vectors = np.array(emb.embed_documents([c.doc_prefix + it.text for it in items]))
            secs = time.perf_counter() - start
            queries = np.array(emb.embed_documents([c.query_prefix + q for q, _, _ in questions]))
            scores = queries @ vectors.T
            ranks: list[int | None] = []
            for qi, (_, source, phrase) in enumerate(questions):
                top = [items[i] for i in np.argsort(-scores[qi])[:k]]
                ranks.append(
                    next(
                        (r for r, it in enumerate(top, 1) if it.source == source and _norm(phrase) in _norm(it.text)),
                        None,
                    )
                )
            print(
                f"{c.label:<26}{vectors.shape[1]:>5}{secs:>6.1f}{sum(r == 1 for r in ranks) / n:>7.0%}"
                f"{sum(r is not None for r in ranks) / n:>7.0%}{sum(1 / r for r in ranks if r) / n:>6.2f}"
            )
        print()


if __name__ == "__main__":
    main()
