"""Score a chunking setup on six quality dimensions.  Run:  uv run python scripts/evaluate_chunks.py

No API key needed (everything runs locally; nothing is written to your real vector store).

  1. Completeness        is all the information still there, and are facts kept whole?
  2. Coherence           does each chunk start/end cleanly and stay on one topic?
  3. Retrieval relevance do the right chunks come back for a question?
  4. Context sufficiency does the retrieved text hold the whole answer, with enough context to understand it?
  5. Redundancy          how much text is repeated between chunks and between retrieved results?
  6. Traceability        can every chunk be tied back to its exact place in the source file?
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import random
import re
from itertools import combinations

import numpy as np
from compare_chunking import QUESTIONS, SKIP_FILES

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import SUPPORTED_SUFFIXES, load_document
from app.chatbot.models import Chunk, Document
from app.chatbot.vectordb.chunking import _SENTENCE_BREAK, get_chunker
from app.chatbot.vectordb.embeddings import Embedder, get_embedder

SETUPS = [("heading", 400, 50), ("paragraph", 400, 50), ("fixed", 400, 50), ("heading", 800, 100)]
SHINGLE = 6  # words per shingle when measuring repeated text


# ------------------------------------------------------------------------------------------------ text helpers
def norm(text: str) -> str:
    """Squash all whitespace to single spaces."""
    return " ".join(text.split())


def body_lines(text: str) -> str:
    """The text without Markdown heading lines (so a heading is not counted as a sentence)."""
    return "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))


def sentences(text: str) -> list[str]:
    """Whole sentences, with hard-wrapped lines joined back together."""
    out: list[str] = []
    for paragraph in re.split(r"\n\s*\n", body_lines(text)):
        out += [s for s in re.split(_SENTENCE_BREAK, norm(paragraph)) if len(s) > 15]
    return out


def clean_starts(text: str) -> tuple[str, set[int]]:
    """The whitespace-squashed text, and the offsets where a paragraph, heading, list item or sentence begins."""
    out = ""
    starts: set[int] = set()
    previous_blank = True
    for line in text.split("\n"):
        squashed = norm(line)
        if not squashed:
            previous_blank = True
            continue
        if out:
            out += " "
        if previous_blank or squashed[0] in "#-*" or squashed[0].isdigit():
            starts.add(len(out))
        out += squashed
        previous_blank = False
    starts.update(m.end() for m in re.finditer(r"(?<=[.!?]) ", out))
    return out, starts


def locate(chunk: Chunk, ndoc: str) -> tuple[int, int] | None:
    """Where the chunk's text sits in the (squashed) source. A repeated heading prefix is ignored if needed."""
    text = norm(chunk.text)
    pos = ndoc.find(text)
    if pos >= 0:
        return pos, pos + len(text)
    if text.startswith("#"):
        rest = norm(chunk.text.partition("\n")[2])
        pos = ndoc.find(rest) if rest else -1
        if pos >= 0:
            return pos, pos + len(rest)
    return None


def shingles(text: str) -> set[tuple[str, ...]]:
    words = norm(text).lower().split()
    return {tuple(words[i : i + SHINGLE]) for i in range(max(len(words) - SHINGLE + 1, 0))}


def has_heading(text: str) -> bool:
    return any(line.lstrip().startswith("#") for line in text.split("\n"))


# ------------------------------------------------------------------------------------------------ the six scores
def completeness(docs: list[Document], chunks: list[Chunk], size: int) -> dict[str, float]:
    by_doc = {d.id: norm(" ".join(c.text for c in chunks if c.doc_id == d.id)) for d in docs}
    words = covered = 0
    sent_total = sent_whole = 0
    for d in docs:
        have = set(by_doc[d.id].split())
        for w in set(d.text.split()):
            if len(w) <= size:
                words += 1
                covered += w in have
        chunk_texts = [norm(c.text) for c in chunks if c.doc_id == d.id]
        for s in sentences(d.text):
            sent_total += 1
            sent_whole += any(s in t for t in chunk_texts)
    facts = sum(
        any(norm(p).lower() in norm(c.text).lower() for c in chunks if c.source == src) for _, src, p in QUESTIONS
    )
    return {
        "word coverage": covered / words,
        "facts kept whole": facts / len(QUESTIONS),
        "sentences kept whole": sent_whole / sent_total,
    }


def coherence(docs: list[Document], chunks: list[Chunk], embedder: Embedder) -> dict[str, float]:
    squashed = {d.id: clean_starts(d.text) for d in docs}
    located = clean_start = clean_end = 0
    for c in chunks:
        ndoc, starts = squashed[c.doc_id]
        span = locate(c, ndoc)
        if span is None:
            continue
        located += 1
        clean_start += span[0] in starts or span[0] == 0
        clean_end += span[1] == len(ndoc) or ndoc[span[1] - 1] in ".!?:)*`"
    single = sum(sum(line.lstrip().startswith("#") for line in c.text.split("\n")) <= 1 for c in chunks)
    # topic cohesion: sentences inside one chunk should be more alike than two random sentences of the same file
    within: list[float] = []
    for c in chunks:
        sents = sentences(c.text)
        if len(sents) >= 2:
            v = np.array(embedder.embed_documents(sents))
            sims = v @ v.T
            within.append(float(sims[np.triu_indices(len(sents), 1)].mean()))
    rnd = random.Random(0)
    random_sims: list[float] = []
    for d in docs:
        sents = sentences(d.text)
        v = np.array(embedder.embed_documents(sents))
        for _ in range(150):
            i, j = rnd.sample(range(len(sents)), 2)
            random_sims.append(float(v[i] @ v[j]))
    return {
        "starts cleanly": clean_start / located,
        "ends cleanly": clean_end / located,
        "one topic per chunk": single / len(chunks),
        "same-chunk similarity": float(np.mean(within)),
        "random-pair similarity": float(np.mean(random_sims)),
    }


def retrieval(
    docs: list[Document], chunks: list[Chunk], embedder: Embedder, k: int
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    vectors = np.array(embedder.embed_documents([c.text for c in chunks]))
    query = np.array([embedder.embed_query(q) for q, _, _ in QUESTIONS])
    scores = query @ vectors.T
    doc_sentences = {d.source: sentences(d.text) for d in docs}
    ranks: list[int | None] = []
    precision, source_precision, sentence_ok, labelled, tokens = [], [], [], [], []
    top_sim, shingle_repeat = [], []
    for qi, (_, src, phrase) in enumerate(QUESTIONS):
        order = list(np.argsort(-scores[qi])[:k])
        top = [chunks[i] for i in order]
        has = [norm(phrase).lower() in norm(c.text).lower() and c.source == src for c in top]
        ranks.append(next((r for r, h in enumerate(has, 1) if h), None))
        precision.append(sum(has) / k)
        source_precision.append(sum(c.source == src for c in top) / k)
        # the sentence that carries the answer must sit whole inside ONE retrieved chunk
        answer_sentences = [s for s in doc_sentences[src] if norm(phrase).lower() in s.lower()]
        sentence_ok.append(any(s in norm(c.text) for s in answer_sentences for c in top if c.source == src))
        labelled.append(all(has_heading(c.text) for c, h in zip(top, has, strict=True) if h) and any(has))
        tokens.append(sum(len(c.text) for c in top) / 4)  # rough: 4 characters per token
        sub = vectors[order] @ vectors[order].T
        top_sim.append(float(sub[np.triu_indices(k, 1)].mean()))
        sets = [shingles(c.text) for c in top]
        total = sum(len(s) for s in sets) or 1
        repeated = sum(len(s & set().union(*(o for j, o in enumerate(sets) if j != i))) for i, s in enumerate(sets))
        shingle_repeat.append(repeated / total)
    n = len(QUESTIONS)
    relevance = {
        "hit@1": sum(r == 1 for r in ranks) / n,
        f"hit@{k}": sum(r is not None for r in ranks) / n,
        "MRR": sum(1 / r for r in ranks if r) / n,
        f"precision@{k} (has the answer)": float(np.mean(precision)),
        f"source precision@{k}": float(np.mean(source_precision)),
    }
    sufficiency = {
        "answer sentence whole in one chunk": float(np.mean(sentence_ok)),
        "answer chunk carries its heading": float(np.mean(labelled)),
        "approx tokens read per question": float(np.mean(tokens)),
    }
    redundancy_top = {
        f"similarity between the top-{k} results": float(np.mean(top_sim)),
        f"text repeated inside the top-{k}": float(np.mean(shingle_repeat)),
    }
    return relevance, sufficiency, redundancy_top


def redundancy(docs: list[Document], chunks: list[Chunk], embedder: Embedder) -> dict[str, float]:
    doc_chars = sum(len(norm(d.text)) for d in docs)
    chunk_chars = sum(len(norm(c.text)) for c in chunks)
    heading_chars = 0
    for c in chunks:
        first, _, rest = c.text.partition("\n")
        heading_chars += len(first) if first.startswith("#") and rest.strip() and c.position > 0 else 0
    repeated = pairs = 0
    for d in docs:
        sets = [shingles(c.text) for c in chunks if c.doc_id == d.id]
        for a, b in combinations(range(len(sets)), 2):
            pairs += 1
            repeated += bool(sets[a] & sets[b])
    vectors = np.array(embedder.embed_documents([c.text for c in chunks]))
    sims = vectors @ vectors.T
    near_duplicates = int((sims[np.triu_indices(len(chunks), 1)] > 0.95).sum())
    return {
        "size expansion (chunk text / source text)": chunk_chars / doc_chars,
        "chunk pairs that share text": repeated / pairs,
        "near-duplicate chunk pairs (cos > 0.95)": float(near_duplicates),
        "characters spent on repeated headings": heading_chars / chunk_chars,
    }


def traceability(docs: list[Document], chunks: list[Chunk], strategy: str, size: int, overlap: int) -> dict[str, float]:
    squashed = {d.id: clean_starts(d.text)[0] for d in docs}
    found = sum(locate(c, squashed[c.doc_id]) is not None for c in chunks)
    chunker = get_chunker(strategy, size, overlap)
    again = [c for d in docs for c in chunker.chunk(d)]
    # simulate an edit: a new paragraph inserted near the top of every file
    stable_id = stable_text = 0
    old_texts = {c.text for c in chunks}
    for d in docs:
        head, _, tail = d.text.partition("\n\n")
        edited = Document(
            id=d.id, text=f"{head}\n\nA brand new paragraph that was added later.\n\n{tail}", source=d.source
        )
        new = chunker.chunk(edited)
        old = {c.id: c.text for c in chunks if c.doc_id == d.id}
        stable_id += sum(old.get(c.id) == c.text for c in new)
        stable_text += sum(c.text in old_texts for c in new)
    new_total = len(chunks) + len(docs)
    return {
        "unique ids": float(len({c.id for c in chunks}) == len(chunks)),
        "ids identical on re-run": float([c.id for c in chunks] == [c.id for c in again]),
        "has doc_id and source": sum(bool(c.doc_id and c.source) for c in chunks) / len(chunks),
        "found verbatim in the source": found / len(chunks),
        "has section heading in metadata": sum("heading" in c.metadata or "section" in c.metadata for c in chunks)
        / len(chunks),
        "has character offsets in metadata": sum("start" in c.metadata or "offset" in c.metadata for c in chunks)
        / len(chunks),
        "ids unchanged after an edit": stable_id / new_total,
        "text unchanged after an edit": stable_text / new_total,
    }


# ------------------------------------------------------------------------------------------------ report
def percent(name: str, value: float) -> str:
    unit_free = ("expansion", "similarity", "MRR", "tokens", "pairs (cos")
    if any(u in name for u in unit_free):
        return f"{value:.2f}" if value < 100 else f"{value:.0f}"
    return f"{value:.0%}"


def main() -> None:
    settings = get_settings()
    k = settings.top_k
    embedder = get_embedder()
    docs = [
        load_document(p)
        for p in sorted(Path(settings.documents_dir).iterdir())
        if p.suffix.lower() in SUPPORTED_SUFFIXES and p.name not in SKIP_FILES
    ]
    results: dict[str, dict[str, dict[str, float]]] = {}
    for strategy, size, overlap in SETUPS:
        label = f"{strategy} {size}"
        chunker = get_chunker(strategy, size, overlap)
        chunks = [c for d in docs for c in chunker.chunk(d)]
        relevance, sufficiency, top_redundancy = retrieval(docs, chunks, embedder, k)
        redundant = redundancy(docs, chunks, embedder) | top_redundancy
        results[label] = {
            "1. Completeness": completeness(docs, chunks, size),
            "2. Coherence": coherence(docs, chunks, embedder),
            "3. Retrieval relevance": relevance,
            "4. Context sufficiency": sufficiency,
            "5. Redundancy": redundant,
            "6. Traceability": traceability(docs, chunks, strategy, size, overlap),
        }
        results[label]["_count"] = {"chunks": float(len(chunks))}

    labels = list(results)
    print(f"{len(docs)} documents, {len(QUESTIONS)} questions, top-k = {k}\n")
    print(f"{'':<50}" + "".join(f"{label:>16}" for label in labels))
    print(f"{'chunks':<50}" + "".join(f"{results[lb]['_count']['chunks']:>16.0f}" for lb in labels))
    for dimension in results[labels[0]]:
        if dimension == "_count":
            continue
        print(f"\n{dimension}")
        for metric in results[labels[0]][dimension]:
            row = "".join(f"{percent(metric, results[lb][dimension][metric]):>16}" for lb in labels)
            print(f"  {metric:<48}{row}")


if __name__ == "__main__":
    main()
