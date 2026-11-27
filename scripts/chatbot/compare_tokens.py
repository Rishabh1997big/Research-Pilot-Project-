"""Measure how many tokens the chat sends to the AI, with each saving off and on.
Run:  uv run python scripts/compare_tokens.py

No API key is needed: a fake model records exactly what it is sent, and retrieval is the real one (real embedder and a
temporary Chroma store built from your documents). Your real vector store is NOT touched.

The three savings (settings in .env):
  SCORE_MARGIN         send only chunks scoring within this distance of the best one
  MIN_SCORE            send no chunks at all when even the best one scores below this
  HISTORY_MAX_TOKENS   keep the earlier conversation within this many tokens

Token counts are estimates (about 4 characters per token). They are only good for comparing the rows below.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"

import tempfile
from dataclasses import dataclass

from compare_chunking import QUESTIONS, SKIP_FILES, _norm
from compare_samples import NEW_QUESTIONS, SAMPLES_DIR
from langchain_core.messages.utils import count_tokens_approximately

from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import load_document
from app.chatbot.models import Message
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.embeddings import get_embedder
from app.chatbot.vectordb.hybrid import HybridRetriever
from app.chatbot.vectordb.reranker import CrossEncoderReranker, RerankingRetriever
from app.chatbot.vectordb.retriever import VectorRetriever
from app.chatbot.vectordb.store import STORES
from tests.chatbot.fakes import FakeChatModel

# A typical short answer, so the conversation history grows like a real one.
REPLY = (
    "According to the documents, the answer is as described in the relevant policy section. In practice this means "
    "you should follow the stated limit, submit the required form or approval before the deadline, and keep any "
    "supporting receipts or written confirmation. If your situation is unusual, for example a part-year employee or "
    "a special project, check the exceptions listed in the same section or ask your manager before relying on it. "
    "Let me know if you would like more detail about any related rule."
)

OFF_TOPIC = [
    "hello", "hi there", "thanks!", "thank you so much", "what is 25 * 4?", "what time is it?", "tell me a joke",
    "who won the world cup in 2018?", "how are you today?", "write me a poem about the sea", "ok", "goodbye",
    "what is the capital of France?", "translate good morning to Spanish", "what is the weather like?",
]  # fmt: skip


@dataclass
class Config:
    label: str
    min_score: float = 0.0
    score_margin: float = 0.0
    history_max_tokens: int = 0
    rerank: bool = False  # Phase 3: fetch more chunks, rerank, send the best few (and no chunks for off-topic messages)


def configs() -> list[Config]:
    s = get_settings()
    return [
        Config("before Phase 2 (all off)"),
        Config("+ score margin only", score_margin=s.score_margin),
        Config("+ min score 0.60 only", min_score=0.60),
        Config(f"+ history {s.history_max_tokens} only", history_max_tokens=s.history_max_tokens),
        Config("Phase 2 (margin + history)", 0.0, s.score_margin, s.history_max_tokens),
        Config("+ rerank only", rerank=True),
        Config("after Phase 3 (your defaults)", 0.0, 0.0, s.history_max_tokens, rerank=True),
    ]


def conversation(turns: int = 24) -> list[str]:
    """A chat of `turns` messages: small talk, a fact to remember, document questions from every file, off-topic
    messages, and at the end a question about the fact."""
    asked = [q for q, _, _ in QUESTIONS[::5][:6] + NEW_QUESTIONS[::3][:11]]
    filler = ["thanks!", "tell me a joke", "what is 25 * 4?", "ok, thank you"]
    chat = ["Hi!", "My name is Priya and I work in the Platform team."]
    i = 0
    while len(chat) < turns - 1:
        chat.append(asked[i % len(asked)] if i % 4 != 3 else filler[(i // 4) % len(filler)])
        i += 1
    return chat + ["By the way, what is my name?"]


def prompt_tokens(llm: FakeChatModel) -> int:
    return count_tokens_approximately(llm.calls[-1])


def build_retriever() -> VectorRetriever:
    settings = get_settings()
    paths = [p for p in sorted(Path(settings.documents_dir).iterdir()) if p.suffix and p.name not in SKIP_FILES]
    chunker, embedder = get_chunker("auto", settings.chunk_size, settings.chunk_overlap), get_embedder()
    chunks = [c for p in paths + sorted(SAMPLES_DIR.iterdir()) for c in chunker.chunk(load_document(p))]
    store = STORES["chroma"](Path(tempfile.mkdtemp()))
    store.add(chunks, embedder.embed_documents([c.text for c in chunks]))
    return VectorRetriever(store, embedder, settings.top_k)


def engine_for(config: Config, retriever: VectorRetriever) -> tuple[LangGraphEngine, FakeChatModel]:
    llm = FakeChatModel(reply=REPLY)
    if config.rerank:
        settings = get_settings()
        inner = (
            HybridRetriever(retriever, candidates=settings.rerank_candidates) if settings.hybrid_search else retriever
        )
        retriever = RerankingRetriever(  # type: ignore[assignment]
            inner,
            CrossEncoderReranker(settings.rerank_model),
            candidates=settings.rerank_candidates,
            keep=settings.rerank_keep,
            min_score=settings.rerank_min_score,
        )
    engine = LangGraphEngine(
        llm,
        retriever,
        [],
        min_score=config.min_score,
        score_margin=config.score_margin,
        history_max_tokens=config.history_max_tokens,
    )
    return engine, llm


def long_chat(config: Config, retriever: VectorRetriever, turns: int = 24) -> tuple[list[int], bool, int | None, int]:
    """Tokens sent on each turn, whether the name is still known on the last turn, when it was forgotten, and how many
    earlier user messages the AI could still see on the last turn."""
    engine, llm = engine_for(config, retriever)
    history: list[Message] = []
    per_turn: list[int] = []
    forgot_at: int | None = None
    for turn, text in enumerate(conversation(turns), 1):
        result = engine.invoke(text, history, "s")
        per_turn.append(prompt_tokens(llm))
        if forgot_at is None and turn > 2 and "Priya" not in "\n".join(str(m.content) for m in llm.calls[-1]):
            forgot_at = turn
        history += [Message(role="user", content=text), Message(role="assistant", content=result.answer)]
    remembered = "Priya" in "\n".join(str(m.content) for m in llm.calls[-1])
    seen = sum(m.type == "human" for m in llm.calls[-1]) - 1
    return per_turn, remembered, forgot_at, seen


def single_questions(config: Config, retriever: VectorRetriever) -> tuple[float, float, float]:
    """Average tokens per question, average chunks sent, and the share of questions whose answer was still sent."""
    engine, llm = engine_for(config, retriever)
    tokens = chunks = kept = 0
    total = answerable = 0
    for question, source, phrase in QUESTIONS + NEW_QUESTIONS:
        full = retriever.retrieve(question)
        has_answer = any(h.chunk.source == source and _norm(phrase) in _norm(h.chunk.text) for h in full)
        result = engine.invoke(question, [], "s")
        tokens += prompt_tokens(llm)
        chunks += len(result.sources)
        total += 1
        if has_answer:  # only count questions the retriever could answer at all
            answerable += 1
            sent = "\n".join(str(m.content) for m in llm.calls[-1])
            kept += any(
                h.chunk.source == source and h.chunk.text in sent for h in full if _norm(phrase) in _norm(h.chunk.text)
            )
    return tokens / total, chunks / total, kept / answerable


def off_topic(config: Config, retriever: VectorRetriever) -> tuple[float, int]:
    """Average tokens per off-topic message, and how many of them still got document chunks."""
    engine, llm = engine_for(config, retriever)
    tokens = with_context = 0
    for message in OFF_TOPIC:
        result = engine.invoke(message, [], "s")
        tokens += prompt_tokens(llm)
        with_context += bool(result.sources)
    return tokens / len(OFF_TOPIC), with_context


def main() -> None:
    retriever = build_retriever()
    n_turns = len(conversation())
    print(f"{n_turns}-turn chat, {len(QUESTIONS + NEW_QUESTIONS)} questions, {len(OFF_TOPIC)} off-topic messages\n")

    print("1. SHORT CHAT (24 turns): tokens sent to the AI per turn")
    print(f"{'setup':<31}{'total':>8}{'turn 5':>8}{'turn 10':>9}{'turn 15':>9}{'turn 20':>9}{'last':>7}  name known?")
    results = {}
    for c in configs():
        per_turn, remembered, forgot_at, _ = long_chat(c, retriever)
        results[c.label] = sum(per_turn)
        memory = "yes" if remembered else f"no (lost at turn {forgot_at})"
        print(
            f"{c.label:<31}{sum(per_turn):>8}{per_turn[4]:>8}{per_turn[9]:>9}{per_turn[14]:>9}{per_turn[19]:>9}"
            f"{per_turn[-1]:>7}  {memory}"
        )
    before, after = results["before Phase 2 (all off)"], results["after Phase 3 (your defaults)"]
    print(f"\n   saved over the chat since before Phase 2: {before - after} tokens ({(before - after) / before:.0%})\n")

    print("2. SINGLE QUESTIONS (no history): is the answer still sent?")
    print(f"{'setup':<31}{'tokens/question':>16}{'chunks sent':>13}{'answer chunk still sent':>25}")
    for c in configs():
        tokens, chunks, kept = single_questions(c, retriever)
        print(f"{c.label:<31}{tokens:>16.0f}{chunks:>13.2f}{kept:>25.1%}")

    print("\n3. OFF-TOPIC MESSAGES (greetings, jokes, sums): tokens and chunks wasted")
    print(f"{'setup':<31}{'tokens/message':>15}{'still got chunks':>18}")
    for c in configs():
        tokens, with_context = off_topic(c, retriever)
        print(f"{c.label:<31}{tokens:>15.0f}{with_context:>14}/{len(OFF_TOPIC)}")

    print("\n4. LONG CHAT (60 turns): the history budget keeps the cost from growing")
    print(f"{'history budget':<31}{'total':>9}{'turn 30':>9}{'turn 45':>9}{'last turn':>11}{'earlier seen':>14}  name?")
    margin = get_settings().score_margin
    for label, budget in [("no limit (before)", 0), ("1000 tokens", 1000), ("2000 tokens", 2000), ("3000 tokens", 3000),
                          ("4000 tokens", 4000)]:  # fmt: skip
        cfg = Config(label, score_margin=margin, history_max_tokens=budget)
        per_turn, remembered, _, seen = long_chat(cfg, retriever, turns=60)
        print(
            f"{label:<31}{sum(per_turn):>9}{per_turn[29]:>9}{per_turn[44]:>9}{per_turn[-1]:>11}{seen:>14}  "
            f"{'yes' if remembered else 'no'}"
        )


if __name__ == "__main__":
    main()
