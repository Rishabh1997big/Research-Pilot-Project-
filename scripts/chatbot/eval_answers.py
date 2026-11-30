"""Check the REAL model's answers (not just retrieval).  Run:  uv run python scripts/eval_answers.py

Add --router to switch on message routing (GRAPH_ROUTER) for the run.

Uses your real LLM from .env, so it spends API quota. To keep that small it asks only ~55 short questions in total and
stops by itself at MAX_CALLS model calls (a hard cap). Tracing is forced off. Your real vector store is NOT touched.

How an answer is judged (no second model, so no extra cost): an answer is CORRECT if it contains one of the "key
facts" listed for that question (for example "24" for the annual-leave question). That is strict but objective.
Groups:
  1. reworded questions   (different words from the documents)
  2. known questions      (close to the documents' words)
  3. off-topic messages   (should get NO sources, and still be answered)
  4. not-in-the-documents (the bot should say it does not know, not invent an answer)
  5. follow-up questions  (needs the earlier turn), with QUERY_REWRITE off and on
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

os.environ["LANGSMITH_TRACING"] = "false"  # never send these runs to LangSmith

import re
import sys
import time
from typing import Any

from compare_tokens import build_retriever
from langchain_core.callbacks import BaseCallbackHandler, UsageMetadataCallbackHandler

from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.chat.llm import get_llm
from app.chatbot.config import get_settings
from app.chatbot.models import Message
from app.chatbot.tools import get_tools
from app.chatbot.vectordb.hybrid import HybridRetriever
from app.chatbot.vectordb.reranker import CrossEncoderReranker, RerankingRetriever

MAX_CALLS = 80  # hard cap on model calls for the whole run
PAUSE_SECONDS = 4.0  # wait between questions, to stay under per-minute limits

# (question, [key facts: the answer is right if it contains ANY of these], source file the answer lives in)
REWORDED = [
    ("How many days off per year does a full-time employee get?", ["24"]),
    ("Can unused vacation roll over to next year?", ["5 unused", "up to 5", "five"]),
    ("What is the nightly hotel limit in New York?", ["260"]),
    ("How late can I still file an expense claim?", ["30 days"]),
    ("How much extra do I get for being on call?", ["200"]),
    ("Who should I report a suspicious email to?", ["security@acmecloud.example"]),
    ("What is the biggest file I can store?", ["5 tb", "5 terabyte", "5tb"]),
    ("How reliable is the service guaranteed to be?", ["99.95"]),
    ("How long do old versions of a file stay available?", ["30 days"]),
    ("Which cipher protects stored data?", ["aes-256", "aes 256"]),
    ("How many products can one order contain through the API?", ["200"]),
    ("What error appears if I send too many requests?", ["429"]),
    ("What if I try to cancel something that already shipped?", ["409"]),
    ("How quickly must a stolen laptop be reported?", ["2 hours", "two hours"]),
    ("How often must production passwords be changed?", ["90 days"]),
    ("What was misconfigured in the checkout outage?", ["pool"]),
    ("Am I allowed to work from home?", ["3 days", "three days"]),
    ("What is the yearly money for courses and conferences?", ["1500", "1,500"]),
    ("On what date do we celebrate Founders Day?", ["12 may", "may 12"]),
    ("How early should I book a flight?", ["14 days", "two weeks"]),
    ("How much warning is needed to end the contract early?", ["90 days"]),
    ("How long does undoing a bad release take?", ["6 minutes", "six minutes"]),
]
KNOWN = [
    ("What is the API rate limit?", ["600"]),
    ("What share of traffic does the canary get?", ["5 percent", "5%"]),
    ("Which law governs the agreement?", ["england"]),
    ("How many customers can join the beta?", ["250"]),
    ("How long did the longest backup restore take?", ["3 hours"]),
    ("What are the core working hours?", ["10:00"]),
    ("How much is the monitor allowance?", ["250"]),
    ("How long was checkout down?", ["47"]),
]
OFF_TOPIC = [("hello", []), ("thanks!", []), ("tell me a joke", []), ("what is 25 * 4?", ["100"])]
NOT_IN_DOCS = [
    "What is the CEO's favourite colour?",
    "What is the dress code on Mars?",
    "What is the capital of France?",
    "Who won the world cup in 2018?",
    "How do I bake a chocolate cake?",
    "What is the population of India?",
]
DONT_KNOW = [
    "don't", "do not", "not mention", "no information", "cannot", "can't", "not find", "isn't", "not specified",
    "unable", "not available", "doesn't", "no record", "not provided", "not contain",
]  # fmt: skip
FOLLOW_UPS = [  # (first question, follow-up that only makes sense after it, key facts of the follow-up's answer)
    ("What is the API rate limit?", "What status code do I get if I exceed it?", ["429"]),
    ("How long was checkout down?", "What caused it?", ["pool"]),
    ("How many days a week can I work remotely?", "And what are the core hours on those days?", ["10:00"]),
    ("How many days of annual leave do I get?", "Can I carry unused ones over?", ["5 unused", "up to 5", "five"]),
]  # fmt: skip


class Budget(BaseCallbackHandler):
    """Counts model calls and stops the run when the cap is reached."""

    raise_error = True

    def __init__(self) -> None:
        self.calls = 0

    def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1
        if self.calls > MAX_CALLS:
            raise RuntimeError(f"stopped: reached the cap of {MAX_CALLS} model calls")


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower().replace(",", "")).strip()


def right(answer: str, keys: list[str]) -> bool:
    return any(norm(k) in norm(answer) for k in keys)


def make_engine(retriever: Any, llm: Any, rewrite: bool, router: bool = False) -> LangGraphEngine:
    s = get_settings()
    return LangGraphEngine(
        llm,
        retriever,
        get_tools(),
        min_score=0.0,
        score_margin=0.0,  # the reranking retriever already filters for itself
        history_max_tokens=s.history_max_tokens,
        rewrite_queries=rewrite,
        router=router,
    )


def ask(engine: LangGraphEngine, text: str, history: list[Message]) -> tuple[str, int]:
    """One turn (with a pause and one retry). OUT: the answer and how many sources were sent."""
    for attempt in (1, 2):
        try:
            result = engine.invoke(text, history, "eval")
            time.sleep(PAUSE_SECONDS)
            return result.answer, len(result.sources)
        except RuntimeError:
            raise  # the call cap: stop everything
        except Exception as exc:  # rate limit etc.
            if attempt == 2:
                raise
            print(f"   (waiting 30 s after {type(exc).__name__})")
            time.sleep(30)
    raise AssertionError


def main() -> None:
    s = get_settings()
    print(f"model: {s.llm_provider}/{s.llm_model}   cap: {MAX_CALLS} calls\n")
    budget, usage = Budget(), UsageMetadataCallbackHandler()
    llm = get_llm()
    llm.callbacks = [budget, usage]
    settings = get_settings()
    base = build_retriever()
    hybrid = HybridRetriever(base, candidates=settings.rerank_candidates) if settings.hybrid_search else base
    retriever = RerankingRetriever(
        hybrid,
        CrossEncoderReranker(settings.rerank_model),
        candidates=settings.rerank_candidates,
        keep=settings.rerank_keep,
        min_score=settings.rerank_min_score,
    )
    router = "--router" in sys.argv
    print(f"routing: {'ON' if router else 'off (classic)'}\n")
    engine = make_engine(retriever, llm, rewrite=False, router=router)
    wrong: list[str] = []

    try:
        for title, group in (("1. REWORDED QUESTIONS", REWORDED), ("2. KNOWN QUESTIONS", KNOWN)):
            ok = 0
            for question, keys in group:
                answer, _ = ask(engine, question, [])
                if right(answer, keys):
                    ok += 1
                else:
                    wrong.append(f"[{title[3:12]}] {question}\n      wanted {keys}; got: {answer[:160]!r}")
            print(f"{title}: {ok}/{len(group)} correct")

        ok = clean = 0
        for message, keys in OFF_TOPIC:
            answer, sources = ask(engine, message, [])
            clean += sources == 0
            ok += bool(answer.strip()) and (right(answer, keys) if keys else True)
        print(f"3. OFF-TOPIC: {clean}/{len(OFF_TOPIC)} got no sources, {ok}/{len(OFF_TOPIC)} answered sensibly")

        honest = 0
        for question in NOT_IN_DOCS:
            answer, _ = ask(engine, question, [])
            honest += any(w in answer.lower() for w in DONT_KNOW)
            if not any(w in answer.lower() for w in DONT_KNOW):
                wrong.append(f"[not in docs] {question}\n      got: {answer[:160]!r}")
        print(f"4. NOT IN THE DOCUMENTS: {honest}/{len(NOT_IN_DOCS)} said they do not know (did not invent)")

        print("5. FOLLOW-UPS (answer to the second question):")
        for rewrite in (False, True):
            eng = make_engine(retriever, llm, rewrite, router)
            ok = 0
            for first, follow, keys in FOLLOW_UPS:
                history: list[Message] = []
                answer, _ = ask(eng, first, history)
                history += [Message(role="user", content=first), Message(role="assistant", content=answer)]
                answer, _ = ask(eng, follow, history)
                if right(answer, keys):
                    ok += 1
                else:
                    mode = "on" if rewrite else "off"
                    wrong.append(f"[follow-up, rewrite={mode}] {first} -> {follow}\n      got: {answer[:160]!r}")
            print(f"   QUERY_REWRITE {'on ' if rewrite else 'off'}: {ok}/{len(FOLLOW_UPS)} correct")
    except RuntimeError as exc:
        print(f"\n!! {exc}")
    finally:
        total = sum(u["total_tokens"] for u in usage.usage_metadata.values())
        print(f"\nmodel calls: {budget.calls}   total tokens used: {total}")
    if wrong:
        print("\nNOT CORRECT (look at these by hand; the key-fact check is strict):")
        print("\n".join(wrong))


if __name__ == "__main__":
    main()
