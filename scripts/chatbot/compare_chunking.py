"""Compare chunking strategies on the sample documents.  Run:  uv run python scripts/compare_chunking.py

No API key is needed: chunking and embeddings both run on your computer, and your real vector store is NOT touched.

For every setup it chunks the documents, embeds the chunks in memory, asks the questions below, and checks whether
the retrieved text contains the fact that answers each question.

Columns in the report:
  chunks     how many pieces were indexed
  avg_len    average characters per indexed piece
  ctx        average characters handed to the LLM per question (top-k results). Less is cheaper and less noisy.
  hit@1      % of questions where the TOP result already contains the answer
  hit@k      % of questions where ANY of the top-k results contains the answer (k = TOP_K from .env)
  MRR        average of 1/rank of the first result containing the answer (1.0 = always first, higher is better)
  md@1       hit@1 on the Markdown files only     txt@1  hit@1 on the plain-text FAQ only
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import re
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import SUPPORTED_SUFFIXES, load_document
from app.chatbot.models import Document
from app.chatbot.vectordb.chunking import _SENTENCE_BREAK, _split_text, _to_chunks, get_chunker
from app.chatbot.vectordb.embeddings import Embedder, get_embedder

# Files that should not be part of the experiment (private data that happens to sit in the folder).
SKIP_FILES = {"Backup-codes-aasritha.valluri.txt"}

# (question, file that holds the answer, a short phrase that must appear in the retrieved text)
QUESTIONS = [
    ("How many days of annual leave do full-time employees get?", "leave_policy.md", "24 days"),
    ("How many weeks of paid parental leave do primary caregivers get?", "leave_policy.md", "26 weeks"),
    ("How many unused leave days can I carry over to next year?", "leave_policy.md", "Up to 5 unused days"),
    ("What happens to my unused vacation days after March?", "leave_policy.md", "expire on 31 March"),
    ("Do I need a medical certificate for sick leave?", "leave_policy.md", "medical certificate"),
    ("How long can a sabbatical be?", "leave_policy.md", "4 to 12 weeks"),
    ("How many paid days do I get after the death of a parent?", "leave_policy.md", "5 paid days"),
    ("How early must I ask for leave of more than 10 working days?", "leave_policy.md", "30 days in advance"),
    ("How much notice is needed for study leave?", "leave_policy.md", "at least 14 days ahead"),
    ("What is the hotel rate cap in New York?", "expense_policy.md", "260 USD"),
    ("What is the meal allowance for international travel?", "expense_policy.md", "75 USD per day"),
    ("Within how many days must I submit an expense claim?", "expense_policy.md", "within 30 days"),
    ("What is the limit for client dinners per person?", "expense_policy.md", "90 USD per person"),
    ("How soon must a lost corporate card be reported?", "expense_policy.md", "within 24 hours"),
    ("Can I buy alcohol on a business trip?", "expense_policy.md", "Alcohol is never reimbursed"),
    ("When is business class allowed?", "expense_policy.md", "written approval from a vice president"),
    ("What do I do if I lose a receipt?", "expense_policy.md", "missing-receipt form"),
    ("How long does the dev-setup script take?", "onboarding_guide.md", "about 20 minutes"),
    ("How many changed lines should a pull request stay under?", "onboarding_guide.md", "400 changed lines"),
    ("When do new engineers join the on-call rotation?", "onboarding_guide.md", "after 3 months"),
    ("How much is the on-call stipend?", "onboarding_guide.md", "200 USD per shift"),
    ("Who do I tell about a phishing email?", "onboarding_guide.md", "security@acmecloud.example"),
    ("Is lunch provided on the first day?", "onboarding_guide.md", "Lunch is on the company"),
    ("What is the maximum size of a single object?", "product_faq.txt", "5 TB"),
    ("How much does the Standard tier cost per GB?", "product_faq.txt", "0.02 USD"),
    ("What uptime does the SLA guarantee?", "product_faq.txt", "99.95 percent"),
    ("How many buckets can an account create?", "product_faq.txt", "100 buckets"),
    ("How long are deleted versions kept?", "product_faq.txt", "kept for 30 days"),
    ("How fast does cross-region replication copy data?", "product_faq.txt", "within 15 minutes"),
    ("What encryption protects my data at rest?", "product_faq.txt", "AES-256"),
]


@dataclass
class Item:
    """One indexed piece: `text` is what gets embedded, `context` is what the LLM would be given if it is retrieved."""

    text: str
    context: str
    source: str
    group: str  # parent id; items sharing a group are the same context and are only returned once


def plain(strategy: str, size: int, overlap: int) -> Callable[[list[Document], Embedder], list[Item]]:
    """A normal strategy from chunking.py: the retrieved text is the chunk itself."""
    chunker = get_chunker(strategy, size, overlap)

    def build(docs: list[Document], embedder: Embedder) -> list[Item]:
        return [Item(c.text, c.text, c.source, c.id) for d in docs for c in chunker.chunk(d)]

    return build


def semantic(size: int, overlap: int) -> Callable[[list[Document], Embedder], list[Item]]:
    """Experimental: embed every sentence and start a new chunk where the meaning drops (below the 25th percentile)."""

    def build(docs: list[Document], embedder: Embedder) -> list[Item]:
        items: list[Item] = []
        for d in docs:
            sentences = [s.strip() for s in re.split(_SENTENCE_BREAK, d.text.strip()) if s.strip()]
            vectors = np.array(embedder.embed_documents(sentences))
            sims = np.sum(vectors[:-1] * vectors[1:], axis=1)  # similarity of each sentence to the next
            cut_below = np.percentile(sims, 25) if len(sims) else 0.0
            pieces: list[str] = []
            current = ""
            for i, sentence in enumerate(sentences):
                topic_changed = i > 0 and sims[i - 1] < cut_below
                if len(sentence) > size:
                    pieces.extend([current] if current else [])
                    pieces.extend(_split_text(sentence, size, overlap))
                    current = ""
                elif current and not topic_changed and len(current) + 1 + len(sentence) <= size:
                    current = f"{current} {sentence}"
                else:
                    pieces.extend([current] if current else [])
                    current = sentence
            pieces.extend([current] if current else [])
            items += [Item(c.text, c.text, c.source, c.id) for c in _to_chunks(d, pieces)]
        return items

    return build


def parent_child(parent_size: int, child_size: int) -> Callable[[list[Document], Embedder], list[Item]]:
    """Experimental: search with small child chunks, but hand the LLM the bigger parent chunk."""
    parent_chunker = get_chunker("paragraph", parent_size, 0)
    child_chunker = get_chunker("recursive", child_size, 0)

    def build(docs: list[Document], embedder: Embedder) -> list[Item]:
        items: list[Item] = []
        for d in docs:
            for parent in parent_chunker.chunk(d):
                children = child_chunker.chunk(Document(id=parent.id, text=parent.text, source=d.source))
                items += [Item(c.text, parent.text, d.source, parent.id) for c in children]
        return items

    return build


# (label, builder). Add your own lines here to try more setups.
SETUPS: list[tuple[str, Callable[[list[Document], Embedder], list[Item]]]] = []
for size, overlap in [(800, 100), (400, 50)]:
    for name in ["fixed", "paragraph", "recursive", "sentence", "heading"]:
        SETUPS.append((f"{name} {size}", plain(name, size, overlap)))
    SETUPS.append((f"semantic {size}", semantic(size, overlap)))
SETUPS.append(("parent-child 800/200", parent_child(800, 200)))
SETUPS.append(("parent-child 800/400", parent_child(800, 400)))


def _norm(text: str) -> str:
    """Lowercase and squash all whitespace, so a phrase split across a line break still matches."""
    return re.sub(r"\s+", " ", text).strip().lower()


def main() -> None:
    settings = get_settings()
    k = settings.top_k
    embedder = get_embedder()
    docs = [
        load_document(p)
        for p in sorted(Path(settings.documents_dir).iterdir())
        if p.suffix.lower() in SUPPORTED_SUFFIXES and p.name not in SKIP_FILES
    ]
    query_vectors = np.array([embedder.embed_query(q) for q, _, _ in QUESTIONS])
    md = [i for i, (_, src, _) in enumerate(QUESTIONS) if src.endswith(".md")]
    txt = [i for i, (_, src, _) in enumerate(QUESTIONS) if src.endswith(".txt")]

    print(f"{len(docs)} documents, {len(QUESTIONS)} questions, top-k = {k}\n")
    header = (
        f"{'setup':<22}{'chunks':>7}{'avg_len':>9}{'ctx':>7}{'hit@1':>7}{'hit@k':>7}{'MRR':>6}{'md@1':>7}{'txt@1':>7}"
    )
    print(header)
    print("-" * len(header))

    for label, build in SETUPS:
        items = build(docs, embedder)
        vectors = np.array(embedder.embed_documents([it.text for it in items]))
        scores = query_vectors @ vectors.T  # cosine similarity (vectors are normalized)
        ranks: list[int | None] = []
        ctx_chars = 0
        misses: list[str] = []
        for qi, (question, source, phrase) in enumerate(QUESTIONS):
            seen: set[str] = set()
            results: list[Item] = []
            for idx in np.argsort(-scores[qi]):  # best first; skip items whose parent was already returned
                if items[idx].group not in seen:
                    seen.add(items[idx].group)
                    results.append(items[idx])
                if len(results) == k:
                    break
            ctx_chars += sum(len(r.context) for r in results)
            rank = next(
                (r for r, it in enumerate(results, 1) if it.source == source and _norm(phrase) in _norm(it.context)),
                None,
            )
            ranks.append(rank)
            if rank is None:
                misses.append(question)
        n = len(QUESTIONS)
        hit1 = sum(r == 1 for r in ranks)
        hitk = sum(r is not None for r in ranks)
        mrr = sum(1 / r for r in ranks if r) / n
        md1 = sum(ranks[i] == 1 for i in md) / len(md)
        txt1 = sum(ranks[i] == 1 for i in txt) / len(txt)
        avg_len = sum(len(it.text) for it in items) / len(items)
        print(
            f"{label:<22}{len(items):>7}{avg_len:>9.0f}{ctx_chars / n:>7.0f}"
            f"{hit1 / n:>7.0%}{hitk / n:>7.0%}{mrr:>6.2f}{md1:>7.0%}{txt1:>7.0%}"
        )
        for m in misses:
            print(f"    missed: {m}")


if __name__ == "__main__":
    main()
