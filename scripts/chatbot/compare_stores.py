"""Compare the two vector stores (json and chroma).  Run:  uv run python scripts/compare_stores.py

Add --quick to skip the 50,000-chunk size.

No API key is needed. Your real vector store is NOT touched: everything is built in temporary folders.

  A  real data      the final chunks and the 93 questions: do both stores return the same chunks, and how fast?
  B  scale          random vectors at 1,000 / 10,000 / 50,000 chunks: save time and search time per question
                    (random vectors are the hardest case for Chroma's approximate search, so its recall is lowest here)
  C  big batch      does `add` accept more chunks in one call than Chroma's own limit (5,461)?
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

os.environ["LANGSMITH_TRACING"] = "false"

import sys
import tempfile
import time

import numpy as np
from compare_chunking import QUESTIONS, SKIP_FILES, _norm
from compare_samples import NEW_QUESTIONS, SAMPLES_DIR

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import load_document
from app.chatbot.models import Chunk
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.embeddings import get_embedder
from app.chatbot.vectordb.store import STORES


def real_data() -> None:
    print("=== A. REAL DATA: json vs chroma on the final chunks ===")
    settings, embedder = get_settings(), get_embedder()
    chunker = get_chunker("auto", settings.chunk_size, settings.chunk_overlap)
    paths = [p for p in sorted(Path(settings.documents_dir).iterdir()) if p.suffix and p.name not in SKIP_FILES]
    paths += sorted(SAMPLES_DIR.iterdir())
    chunks = [c for p in paths for c in chunker.chunk(load_document(p))]
    vectors = embedder.embed_documents([c.text for c in chunks])
    questions = QUESTIONS + NEW_QUESTIONS
    query_vectors = [embedder.embed_query(q) for q, _, _ in questions]
    results = {}
    for name in ("json", "chroma"):
        started = time.perf_counter()
        store = STORES[name](Path(tempfile.mkdtemp()))
        store.add(chunks, vectors)
        save = time.perf_counter() - started
        started = time.perf_counter()
        runs = [[store.search(v, 4) for v in query_vectors] for _ in range(5)]
        per_question = (time.perf_counter() - started) / (5 * len(questions)) * 1000
        hit1 = hit4 = 0
        for (_, source, phrase), hits in zip(questions, runs[0], strict=True):
            good = [h.chunk.source == source and _norm(phrase) in _norm(h.chunk.text) for h in hits]
            hit1 += bool(good and good[0])
            hit4 += any(good)
        results[name] = (runs[0], save, per_question, hit1, hit4)
    same = sum(
        [h.chunk.id for h in a] == [h.chunk.id for h in b]
        for a, b in zip(results["json"][0], results["chroma"][0], strict=True)
    )
    worst = max(
        abs(x.score - y.score)
        for a, b in zip(results["json"][0], results["chroma"][0], strict=True)
        for x, y in zip(a, b, strict=True)
    )
    print(
        f"{len(chunks)} chunks | the same top-4 on {same} of {len(questions)} questions | largest score gap {worst:.7f}"
    )
    for name, (_, save, per_question, hit1, hit4) in results.items():
        print(
            f"  {name:7} hit@1 {hit1 / len(questions):.0%}  hit@4 {hit4 / len(questions):.0%}  "
            f"search {per_question:.2f} ms  save all {save:.2f} s"
        )


def fake(n: int, rng: np.random.Generator) -> tuple[list[Chunk], np.ndarray]:
    vectors = rng.standard_normal((n, 384)).astype("float32")
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    chunks = [Chunk(id=f"c:{i}", doc_id=f"d{i // 20}", text=f"chunk {i}", source="s.md", position=i) for i in range(n)]
    return chunks, vectors


def scale(sizes: tuple[int, ...]) -> None:
    print("\n=== B. SCALE: random 384-number vectors ===")
    print(f"{'chunks':>7} | {'store':7} | {'save all':>9} | {'search (ms)':>11} | notes")
    rng = np.random.default_rng(7)
    for n in sizes:
        chunks, vectors = fake(n, rng)
        queries = rng.standard_normal((100, 384)).astype("float32")
        queries /= np.linalg.norm(queries, axis=1, keepdims=True)
        exact = np.argsort(-(vectors @ queries.T), axis=0)[:10].T
        started = time.perf_counter()
        for q in queries:
            np.argsort(-(vectors @ q))[:10]
        brute = (time.perf_counter() - started) / 100 * 1000
        chroma = STORES["chroma"](Path(tempfile.mkdtemp()))
        started = time.perf_counter()
        for i in range(0, n, 5000):
            chroma.add(chunks[i : i + 5000], vectors[i : i + 5000].tolist())
        save = time.perf_counter() - started
        started = time.perf_counter()
        found = [[int(h.chunk.id.split(":")[1]) for h in chroma.search(q.tolist(), 10)] for q in queries]
        per = (time.perf_counter() - started) / 100 * 1000
        recall = np.mean([len(set(f) & set(e)) / 10 for f, e in zip(found, exact, strict=True)])
        print(f"{n:>7} | {'chroma':7} | {save:>7.1f} s | {per:>11.2f} | approx.; {recall:.0%} of exact top-10 found")
        if n <= 10_000:
            folder = Path(tempfile.mkdtemp())
            json_store = STORES["json"](folder)
            started = time.perf_counter()
            json_store.add(chunks, vectors.tolist())
            save = time.perf_counter() - started
            started = time.perf_counter()
            for q in queries[:20]:
                json_store.search(q.tolist(), 10)
            per = (time.perf_counter() - started) / 20 * 1000
            size = os.path.getsize(folder / "vectors.json") / 1e6
            print(f"{n:>7} | {'json':7} | {save:>7.1f} s | {per:>11.2f} | exact; the file is {size:.0f} MB")
        print(f"{n:>7} | {'NumPy':7} | {'-':>9} | {brute:>11.2f} | exact, over a ready matrix (no file)")


def big_batch() -> None:
    print("\n=== C. ONE VERY LARGE BATCH (Chroma's own limit is 5,461 per call) ===")
    rng = np.random.default_rng(3)
    for n in (5_000, 6_000, 12_000):
        chunks, vectors = fake(n, rng)
        chroma = STORES["chroma"](Path(tempfile.mkdtemp()))
        try:
            chroma.add(chunks, vectors.tolist())
            print(f"  add({n} chunks) in one call: OK, count = {chroma.count()}")
        except Exception as exc:
            print(f"  add({n} chunks) in one call: FAILS -> {type(exc).__name__}: {str(exc)[:100]}")


if __name__ == "__main__":
    real_data()
    scale((1_000, 10_000) if "--quick" in sys.argv else (1_000, 10_000, 50_000))
    big_batch()
