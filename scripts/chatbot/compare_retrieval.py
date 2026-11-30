"""Measure retrieval quality: plain vector search against reranking.  Run:  uv run python scripts/compare_retrieval.py

A reranker reads the question and a chunk TOGETHER and scores how well the chunk answers it, which is much more precise
than comparing two vectors made separately. The plan: fetch more chunks (the candidates), rerank them, send the best.

No API key is needed. Models are downloaded on first use. Your real vector store is NOT touched.

Columns:
  hit@1   % of questions where the TOP chunk contains the answer
  hit@N   % where any of the N chunks that would be SENT contains the answer
  MRR     average of 1/rank of the first correct chunk (1.0 = always first)
  chars   average characters of chunk text sent to the AI per question (less = cheaper)
  ms      average time per question for the search plus the rerank
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import tempfile
import time
from collections.abc import Callable
from typing import Any

import torch
from compare_chunking import QUESTIONS, SKIP_FILES, _norm
from compare_samples import NEW_QUESTIONS, SAMPLES_DIR
from sentence_transformers import CrossEncoder

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import load_document
from app.chatbot.models import RetrievedChunk
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.embeddings import get_embedder
from app.chatbot.vectordb.hybrid import HybridRetriever
from app.chatbot.vectordb.reranker import CrossEncoderReranker, RerankingRetriever
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import STORES

OFF_TOPIC = [
    "hello", "hi there", "thanks!", "thank you so much", "what is 25 * 4?", "what time is it?", "tell me a joke",
    "who won the world cup in 2018?", "how are you today?", "write me a poem about the sea", "ok", "goodbye",
    "what is the capital of France?", "translate good morning to Spanish", "what is the weather like?",
]  # fmt: skip

# Reworded questions: different words from the documents, so they test meaning, not copied phrasing.
# (question, file, phrase that must be in the chunk). Checked against the files when the script starts.
REWORDED = [
    ("How many days off per year does a full-time employee get?", "leave_policy.md", "24 days"),
    ("Can unused vacation roll over to next year?", "leave_policy.md", "Up to 5 unused days"),
    ("What is the nightly hotel limit in New York?", "expense_policy.md", "260 USD"),
    ("How late can I still file an expense claim?", "expense_policy.md", "within 30 days"),
    ("How much extra do I get for being on call?", "onboarding_guide.md", "200 USD per shift"),
    ("Who should I report a suspicious email to?", "onboarding_guide.md", "security@acmecloud.example"),
    ("What is the biggest file I can store?", "product_faq.txt", "5 TB"),
    ("How reliable is the service guaranteed to be?", "product_faq.txt", "99.95 percent"),
    ("How long do old versions of a file stay available?", "product_faq.txt", "kept for 30 days"),
    ("Which cipher protects stored data?", "product_faq.txt", "AES-256"),
    ("How many products can one order contain through the API?", "api_reference.md", "items in one order is 200"),
    ("What error appears if I send too many requests?", "api_reference.md", "status 429"),
    ("What if I try to cancel something that already shipped?", "api_reference.md", "status 409"),
    ("How quickly must a stolen laptop be reported?", "security_memo.txt", "within 2 hours"),
    ("How often must production passwords be changed?", "security_memo.txt", "every 90 days"),
    ("What was misconfigured in the checkout outage?", "incident_postmortem.md", "pool size to 5 instead of 50"),
    ("Am I allowed to work from home?", "company_handbook.docx", "up to 3 days per week"),
    ("What is the yearly money for courses and conferences?", "company_handbook.docx", "1500 USD"),
    ("On what date do we celebrate Founders Day?", "holiday_calendar.html", "Founders Day: 12 May"),
    ("How early should I book a flight?", "travel_booking_steps.txt", "at least 14 days before departure"),
    ("How much warning is needed to end the contract early?", "service_agreement.txt", "90 days written notice"),
    ("How long does undoing a bad release take?", "deployment_runbook.md", "about 6 minutes"),
]

# Keyword-style queries: codes, names, numbers and paths, the kind of thing meaning-based search can miss.
KEYWORD_STYLE = [
    ("extension 4410", "it_helpdesk_faq.txt", "extension 4410"),
    ("AcmeGuest wifi", "it_helpdesk_faq.txt", "AcmeGuest"),
    ("SOC 2 Type II", "security_memo.txt", "SOC 2 Type II"),
    ("0800 555 0199", "travel_booking_steps.txt", "0800 555 0199"),
    ("hotfix/ branch name", "deployment_runbook.md", "hotfix/"),
    ("p95 latency", "deployment_runbook.md", "p95 latency"),
    ("break-glass accounts", "security_memo.txt", "break-glass"),
    ("Retry-After header", "api_reference.md", "Retry-After"),
    ("status 409", "api_reference.md", "status 409"),
    ("AES-256", "product_faq.txt", "AES-256"),
    ("SAML", "changelog.md", "SAML"),
    ("reset.acmecloud.example", "it_helpdesk_faq.txt", "reset.acmecloud.example"),
    ("security@acmecloud.example", "onboarding_guide.md", "security@acmecloud.example"),
    ("Authorization header bearer", "api_reference.md", "Authorization header"),
    ("#releases channel", "deployment_runbook.md", "#releases"),
    ("POST /orders", "api_reference.md", "POST /orders"),
    ("DELETE /orders/{id}", "api_reference.md", "DELETE /orders/{id}"),
    ("1.5 percent per month", "service_agreement.txt", "1.5 percent per month"),
    ("England and Wales", "service_agreement.txt", "England and Wales"),
    ("larger than 2 GB", "changelog.md", "larger than 2 GB"),
    ("600 requests per minute", "changelog.md", "600 requests per minute"),
    ("6-digit PIN", "security_memo.txt", "6-digit PIN"),
]

MORE_OFF_TOPIC = [
    "good morning", "good evening!", "hey, are you there?", "thanks a lot, that helps", "great, thank you", "cool",
    "can you help me?", "what can you do?", "who are you?", "are you a robot?", "see you later", "bye bye",
    "what is 12 + 30?", "square root of 144?", "convert 10 miles to km", "what is the date today?",
    "tell me something funny", "sing me a song", "what is the meaning of life?", "recommend a good movie",
    "who is the president of the United States?", "how tall is Mount Everest?", "what is the speed of light?",
    "how do I cook pasta?", "write a haiku about autumn", "translate hello to French", "what is Python?",
    "can you write code for me?", "explain quantum physics simply", "what is your favourite colour?",
]  # fmt: skip

RERANKERS = ["cross-encoder/ms-marco-MiniLM-L-6-v2"]  # BAAI/bge-reranker-base was slower and less accurate here
CANDIDATES = 10  # how many chunks the vector search hands to the reranker

Retrieve = Callable[[str], list[RetrievedChunk]]


def build() -> VectorRetriever:
    settings = get_settings()
    paths = [p for p in sorted(Path(settings.documents_dir).iterdir()) if p.suffix and p.name not in SKIP_FILES]
    chunker, embedder = get_chunker("auto", settings.chunk_size, settings.chunk_overlap), get_embedder()
    chunks = [c for p in paths + sorted(SAMPLES_DIR.iterdir()) for c in chunker.chunk(load_document(p))]
    store = STORES["chroma"](Path(tempfile.mkdtemp()))
    store.add(chunks, embedder.embed_documents([c.text for c in chunks]))
    return VectorRetriever(store, embedder, CANDIDATES)


def rerank(model: Any, question: str, hits: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """The same chunks, best first by the reranker's score (the score replaces the vector score)."""
    # Sigmoid forces a 0..1 score for any model (some return raw numbers like -5 to +5, some already return 0..1).
    scores = model.predict(
        [(question, h.chunk.text) for h in hits], activation_fn=torch.nn.Sigmoid(), show_progress_bar=False
    )
    ranked = sorted(zip(scores, hits, strict=True), key=lambda pair: float(pair[0]), reverse=True)
    return [RetrievedChunk(chunk=h.chunk, score=float(s)) for s, h in ranked]


def evaluate(label: str, retrieve: Retrieve, send: int, questions: list[tuple[str, str, str]]) -> None:
    ranks: list[int | None] = []
    chars = 0
    start = time.perf_counter()
    for question, source, phrase in questions:
        top = retrieve(question)[:send]
        chars += sum(len(h.chunk.text) for h in top)
        ranks.append(
            next(
                (r for r, h in enumerate(top, 1) if h.chunk.source == source and _norm(phrase) in _norm(h.chunk.text)),
                None,
            )
        )
    ms = (time.perf_counter() - start) / len(questions) * 1000
    n = len(questions)
    print(
        f"{label:<44}{sum(r == 1 for r in ranks) / n:>7.0%}{sum(r is not None for r in ranks) / n:>7.0%}"
        f"{sum(1 / r for r in ranks if r) / n:>7.2f}{chars / n:>8.0f}{ms:>7.0f}"
    )


def separation(retrieve: Retrieve, questions: list[tuple[str, str, str]]) -> None:
    """Can one score cutoff tell real questions from greetings and jokes? Uses the score of the TOP chunk."""
    real = sorted(retrieve(q)[0].score for q, _, _ in questions)
    off = sorted(retrieve(m)[0].score for m in OFF_TOPIC)
    print(f"      real questions: top score min {real[0]:.3f}, 5th percentile {real[int(0.05 * len(real))]:.3f}")
    print(f"      off-topic     : top score max {off[-1]:.3f}, median {off[len(off) // 2]:.3f}")
    # Best single cutoff: the one that sorts the most messages correctly (real kept, off-topic dropped).
    best = max(((sum(s >= t for s in real) + sum(s < t for s in off)) / (len(real) + len(off)), t) for t in real + off)
    lost = sum(s < best[1] for s in real)
    skipped = sum(s < best[1] for s in off)
    print(
        f"      best cutoff {best[1]:.3f}: sorts {best[0]:.0%} of messages correctly "
        f"(loses {lost}/{len(real)} real questions, skips context for {skipped}/{len(off)} off-topic)"
    )


def check_reworded() -> None:
    """Stop early if a reworded question points at text that is not in its file."""
    settings = get_settings()
    folders = [Path(settings.documents_dir), SAMPLES_DIR]
    for question, name, phrase in REWORDED + KEYWORD_STYLE:
        path = next(f / name for f in folders if (f / name).exists())
        assert _norm(phrase) in _norm(load_document(path).text), f"phrase not in {name}: {phrase!r} ({question})"


def floor_table(retrieve: Retrieve) -> None:
    """If the best chunk scores below the floor, send no chunks at all. What does each floor cost and save?"""
    real_old = [retrieve(q)[0].score for q, _, _ in QUESTIONS + NEW_QUESTIONS]
    real_new = [retrieve(q)[0].score for q, _, _ in REWORDED]
    off_old = [retrieve(m)[0].score for m in OFF_TOPIC]
    off_new = [retrieve(m)[0].score for m in MORE_OFF_TOPIC]
    print(f"{'floor':>8}{'lost (93 known)':>17}{'lost (22 reworded)':>20}{'skipped (15)':>14}{'skipped (30 new)':>18}")
    for floor in (0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1):
        print(
            f"{floor:>8}{sum(x < floor for x in real_old):>17}{sum(x < floor for x in real_new):>20}"
            f"{sum(x < floor for x in off_old):>14}{sum(x < floor for x in off_new):>18}"
        )


def compare_search_methods(retriever: VectorRetriever) -> None:
    """Vector search, keyword search, hybrid, and each with the reranker, built from the project's own classes."""
    hybrid = HybridRetriever(retriever, candidates=CANDIDATES)
    reranker = CrossEncoderReranker(RERANKERS[0])
    vector_rerank = RerankingRetriever(retriever, reranker, candidates=CANDIDATES, keep=3)
    hybrid_rerank = RerankingRetriever(hybrid, reranker, candidates=CANDIDATES, keep=3)

    def keyword(question: str) -> list[RetrievedChunk]:
        index = hybrid._keyword_index()
        return index.search(question, 10) if index is not None else []

    methods: list[tuple[str, Retrieve, int]] = [
        ("vector, send 4 (original)", lambda q: retriever.retrieve(q), 4),
        ("keyword (BM25) only, send 3", keyword, 3),
        ("hybrid (vector + BM25), send 3", lambda q: hybrid.retrieve(q), 3),
        ("vector -> rerank, send 3", lambda q: vector_rerank.retrieve(q), 3),
        ("hybrid -> rerank, send 3 (your app)", lambda q: hybrid_rerank.retrieve(q), 3),
    ]
    sets = {"93 known": QUESTIONS + NEW_QUESTIONS, "22 reworded": REWORDED, "22 keyword-style": KEYWORD_STYLE}
    print(f"{'search method':<38}" + "".join(f"{name:>26}" for name in sets))
    print(f"{'':<38}" + "".join(f"{'top-1 right / sent':>26}" for _ in sets))
    for label, fn, send in methods:
        row = f"{label:<38}"
        for questions in sets.values():
            top1 = sent = 0
            for question, source, phrase in questions:
                top = fn(question)[:send]
                found = [h.chunk.source == source and _norm(phrase) in _norm(h.chunk.text) for h in top]
                sent += any(found)
                top1 += bool(found) and found[0]
            row += f"{top1 / len(questions):>13.0%} / {sent / len(questions):<10.0%}"
        print(row)


def main() -> None:
    check_reworded()
    retriever = build()
    print(
        "SEARCH METHODS (top chunk right = the first chunk holds the answer; answer sent = it is among the chunks sent)"
    )
    compare_search_methods(retriever)
    print()
    questions = QUESTIONS + NEW_QUESTIONS
    print(f"{len(questions)} questions, {len(OFF_TOPIC)} off-topic messages, {CANDIDATES} candidates per question\n")

    def vector(question: str) -> list[RetrievedChunk]:
        return retriever.retrieve(question)

    ceiling = sum(
        any(h.chunk.source == s and _norm(p) in _norm(h.chunk.text) for h in vector(q)) for q, s, p in questions
    )
    print(f"The answer is somewhere in the {CANDIDATES} candidates for {ceiling}/{len(questions)} questions: ")
    print("that is the most any reranker can reach.\n")

    header = f"{'setup':<44}{'hit@1':>7}{'hit@N':>7}{'MRR':>7}{'chars':>8}{'ms':>7}"
    print(header)
    print("-" * len(header))
    for send in (4, 3, 2):
        evaluate(f"vector search only, send top {send}", vector, send, questions)
    for name in RERANKERS:
        try:
            model = CrossEncoder(name)
        except Exception as exc:  # a model that cannot be downloaded must not stop the others
            print(f"{name}: skipped ({type(exc).__name__}: {str(exc)[:70]})")
            continue

        def reranked(question: str, model: Any = model) -> list[RetrievedChunk]:
            return rerank(model, question, vector(question))

        short = name.split("/")[-1]
        for send in (4, 3, 2):
            evaluate(f"{short}: rerank {CANDIDATES}, send top {send}", reranked, send, questions)
        print(f"   {short}: can the score tell real questions from off-topic messages?")
        separation(reranked, questions)
    print("\n   vector search only (for comparison):")
    separation(vector, questions)

    model = CrossEncoder(RERANKERS[0])

    def reranked_best(question: str) -> list[RetrievedChunk]:
        return rerank(model, question, vector(question))

    print("\nREWORDED QUESTIONS (different words from the documents), top chunk right / answer in what is sent:")
    print(f"{'setup':<44}{'hit@1':>7}{'hit@N':>7}{'MRR':>7}{'chars':>8}{'ms':>7}")
    evaluate("vector search only, send top 4", vector, 4, REWORDED)
    evaluate("vector search only, send top 2", vector, 2, REWORDED)
    evaluate("MiniLM-L-6 rerank 10, send top 3", reranked_best, 3, REWORDED)
    evaluate("MiniLM-L-6 rerank 10, send top 2", reranked_best, 2, REWORDED)

    print("\nFLOOR ON THE RERANKER SCORE (0 to 1): tested on questions and messages not used to pick it")
    floor_table(reranked_best)


if __name__ == "__main__":
    main()
