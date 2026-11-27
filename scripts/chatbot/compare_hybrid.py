"""Is heading-aware chunking the most efficient, or do we need a hybrid?
Run:  uv run python scripts/compare_hybrid.py

No API key needed. Builds on scripts/compare_chunking.py (same 30 questions and documents;
your real store is untouched).

Part 1  Token cost and hybrid chunking (heading + parent-child), and top-k.
Part 2  Hybrid SEARCH = vector search + keyword search (BM25) merged by reciprocal rank fusion (RRF). The keyword
        side is tested raw, with preprocessing (stop-words removed + simple stemming), and with a smaller vote.
Part 3  Every chunking strategy, vector-only versus the best hybrid search, to get the final answer.

Tokens are counted with tiktoken (cl100k_base), a close estimate for other models too.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import math
import re
from collections import Counter
from collections.abc import Callable

import numpy as np
import tiktoken
from compare_chunking import QUESTIONS, SKIP_FILES, Item, _norm, plain

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import SUPPORTED_SUFFIXES, load_document
from app.chatbot.models import Document
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.embeddings import Embedder, get_embedder

Builder = Callable[[list[Document], Embedder], list[Item]]
ENC = tiktoken.get_encoding("cl100k_base")

# Very common words that say nothing about the topic. Raw keyword search counts them; clean keyword search drops them.
STOPWORDS = set(
    "a an the and or but of to in on at by for with from as is are was were be been being do does did i me my we our "
    "you your he she it its they them their this that these those what which who whom how when where why can could "
    "should would will shall may might must have has had not no if so than then there about into over after before "
    "up out any each per get got take tell".split()
)


def stem(word: str) -> str:
    """A tiny rule-based stemmer: cut common endings so 'receipts' and 'receipt' match. (No extra library needed.)"""
    for ending in ("ing", "edly", "ed", "es", "ly", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def words(text: str, clean: bool) -> list[str]:
    tokens = re.findall(r"\w+", text.lower())
    if not clean:
        return tokens
    return [stem(t) for t in tokens if t not in STOPWORDS]


def bm25_scores(items: list[Item], query: str, clean: bool, k1: float = 1.5, b: float = 0.75) -> np.ndarray:
    """Classic keyword scoring: rare words that appear in a piece count more. Small pure-Python version."""
    docs = [words(it.text, clean) for it in items]
    avg_len = sum(len(d) for d in docs) / len(docs)
    df: Counter[str] = Counter(w for d in docs for w in set(d))
    n = len(docs)
    scores = np.zeros(n)
    for i, d in enumerate(docs):
        tf = Counter(d)
        for w in set(words(query, clean)):
            if w in tf:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                scores[i] += idf * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * len(d) / avg_len))
    return scores


# A search mode: (label, use keyword search, preprocess the keywords, vote of the keyword side in the merge)
Mode = tuple[str, bool, bool, float]
VECTOR: Mode = ("vector only", False, False, 0.0)
KW_RAW: Mode = ("+ keyword (raw)", True, False, 1.0)
KW_CLEAN: Mode = ("+ keyword (clean)", True, True, 1.0)
KW_CLEAN_HALF: Mode = ("+ keyword (clean, half vote)", True, True, 0.5)


def ranking(dense: np.ndarray, items: list[Item], query: str, mode: Mode) -> list[int]:
    """Item indexes, best first. With keyword search on, vector order and keyword order are merged (RRF)."""
    _, use_keyword, clean, weight = mode
    dense_order = list(np.argsort(-dense))
    if not use_keyword:
        return dense_order
    keyword_order = list(np.argsort(-bm25_scores(items, query, clean)))
    fused: dict[int, float] = {}
    for order, vote in ((dense_order, 1.0), (keyword_order, weight)):
        for rank, idx in enumerate(order, 1):
            fused[int(idx)] = fused.get(int(idx), 0.0) + vote / (60 + rank)
    return sorted(fused, key=lambda i: -fused[i])


def heading_parent_child(parent_size: int, child_size: int) -> Builder:
    """Hybrid chunking: search small child pieces, but give the LLM the whole heading section they came from."""
    parent_chunker = get_chunker("heading", parent_size, 0)
    child_chunker = get_chunker("recursive", child_size, 0)

    def build(docs: list[Document], embedder: Embedder) -> list[Item]:
        items: list[Item] = []
        for d in docs:
            for parent in parent_chunker.chunk(d):
                children = child_chunker.chunk(Document(id=parent.id, text=parent.text, source=d.source))
                items += [Item(c.text, parent.text, d.source, parent.id) for c in children]
        return items

    return build


class Index:
    """A built setup: its pieces and their embeddings (computed once, reused by every search mode)."""

    def __init__(self, items: list[Item], embedder: Embedder) -> None:
        self.items = items
        self.vectors = np.array(embedder.embed_documents([it.text for it in items]))


def evaluate(index: Index, query_vectors: np.ndarray, k: int, mode: Mode) -> dict[str, float]:
    scores = query_vectors @ index.vectors.T
    ranks: list[int | None] = []
    tokens = 0
    for qi, (question, source, phrase) in enumerate(QUESTIONS):
        seen: set[str] = set()
        results: list[Item] = []
        for idx in ranking(scores[qi], index.items, question, mode):
            if index.items[idx].group not in seen:
                seen.add(index.items[idx].group)
                results.append(index.items[idx])
            if len(results) == k:
                break
        tokens += sum(len(ENC.encode(r.context)) for r in results)
        found = (r for r, it in enumerate(results, 1) if it.source == source and _norm(phrase) in _norm(it.context))
        ranks.append(next(found, None))
    n = len(QUESTIONS)
    return {
        "hit1": sum(r == 1 for r in ranks) / n,
        "hitk": sum(r is not None for r in ranks) / n,
        "mrr": sum(1 / r for r in ranks if r) / n,
        "tokens": tokens / n,
    }


def row(label: str, pieces: int, m: dict[str, float]) -> str:
    return (
        f"{label:<40}{pieces:>7}{m['hit1']:>7.0%}{m['hitk']:>7.0%}{m['mrr']:>6.2f}"
        f"{m['tokens']:>10.0f}{m['hit1'] / (m['tokens'] / 1000):>18.2f}"
    )


HEADER = f"{'setup':<40}{'pieces':>7}{'hit@1':>7}{'hit@k':>7}{'MRR':>6}{'tokens/q':>10}{'hit@1 per 1k tok':>18}"


def main() -> None:
    settings = get_settings()
    k = settings.top_k
    embedder = get_embedder()
    docs = [
        load_document(p)
        for p in sorted(Path(settings.documents_dir).iterdir())
        if p.suffix.lower() in SUPPORTED_SUFFIXES and p.name not in SKIP_FILES
    ]
    qv = np.array([embedder.embed_query(q) for q, _, _ in QUESTIONS])
    print(f"{len(docs)} documents, {len(QUESTIONS)} questions, top-k = {k}\n")

    print("PART 1: token cost and hybrid chunking (vector search only)")
    print(HEADER)
    print("-" * len(HEADER))
    part1: list[tuple[str, Builder]] = [
        ("paragraph 800 (old default)", plain("paragraph", 800, 100)),
        ("heading 300", plain("heading", 300, 50)),
        ("heading 400", plain("heading", 400, 50)),
        ("heading 600", plain("heading", 600, 75)),
        ("heading 800", plain("heading", 800, 100)),
        ("heading 1200", plain("heading", 1200, 150)),
        ("heading+child 800/200 (hybrid chunking)", heading_parent_child(800, 200)),
    ]
    for label, build in part1:
        index = Index(build(docs, embedder), embedder)
        print(row(label, len(index.items), evaluate(index, qv, k, VECTOR)))

    print("\nPART 2: hybrid SEARCH on heading chunks (does preprocessing the keywords help?)")
    print(HEADER)
    print("-" * len(HEADER))
    for size, overlap in ((400, 50), (800, 100)):
        index = Index(plain("heading", size, overlap)(docs, embedder), embedder)
        for mode in (VECTOR, KW_RAW, KW_CLEAN, KW_CLEAN_HALF):
            print(row(f"heading {size} {mode[0]}", len(index.items), evaluate(index, qv, k, mode)))

    print("\nPART 3: every chunking strategy, vector only vs best hybrid search (clean keywords)")
    print(HEADER)
    print("-" * len(HEADER))
    for size, overlap in ((400, 50), (800, 100)):
        for name in ("fixed", "paragraph", "recursive", "sentence", "heading"):
            index = Index(plain(name, size, overlap)(docs, embedder), embedder)
            for mode in (VECTOR, KW_CLEAN):
                print(row(f"{name} {size} {mode[0]}", len(index.items), evaluate(index, qv, k, mode)))

    print("\nTop-k sensitivity for heading 400 (vector only):")
    print(f"{'k':>3}{'hit@1':>8}{'hit@k':>8}{'MRR':>7}{'tokens/q':>10}")
    index = Index(plain("heading", 400, 50)(docs, embedder), embedder)
    for kk in (1, 2, 3, 4, 5, 6):
        m = evaluate(index, qv, kk, VECTOR)
        print(f"{kk:>3}{m['hit1']:>8.0%}{m['hitk']:>8.0%}{m['mrr']:>7.2f}{m['tokens']:>10.0f}")


if __name__ == "__main__":
    main()
