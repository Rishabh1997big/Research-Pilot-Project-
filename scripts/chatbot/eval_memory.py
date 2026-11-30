"""Does conversation memory help?  Run:  uv run python scripts/eval_memory.py

Uses your real LLM from .env, so it spends a little API quota: about 15 model calls, with a hard stop at MAX_CALLS.
The long chat is SCRIPTED (its questions and replies are fixed text), so only the memory update and the probe
questions call the model. Tracing is forced off. Nothing is written to your real data.

The chat starts with the user giving their name, team and a question about a hotel limit, then goes on long enough
that those messages no longer fit in HISTORY_MAX_TOKENS. At the end three probe questions ask about the beginning.
Each of four setups answers them: classic (no memory), summary only, facts only, both.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

os.environ["LANGSMITH_TRACING"] = "false"

import time
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler, UsageMetadataCallbackHandler

from app.chatbot.chat.engine import LangGraphEngine, _dropped_count
from app.chatbot.chat.llm import get_llm
from app.chatbot.chat.memory import in_memory_store, load_memory
from app.chatbot.config import get_settings
from app.chatbot.models import Message

MAX_CALLS = 40
PAUSE = 2.0

FILLER_REPLY = (
    "According to the documents, the answer is as described in the relevant policy section. In practice this means "
    "you should follow the stated limit, submit the required form or approval before the deadline, and keep any "
    "supporting receipts. If your situation is unusual, check the exceptions listed in the same section or ask your "
    "manager before relying on it. Let me know if you would like more detail about any related rule."
)
SCRIPT: list[tuple[str, str]] = [
    (
        "Hi! My name is Priya and I work in the Platform team in Pune. I prefer short answers.",
        "Nice to meet you, Priya! I'll keep my answers short.",
    ),
    ("What is the nightly hotel limit in New York?", "The nightly hotel limit in New York is 260 USD."),
]
FILLER_QUESTIONS = [
    "How many days of annual leave do I get?", "tell me a joke", "How do I submit an expense claim?",
    "What is the weather like in Pune today?", "How long do old file versions stay available?", "thanks!",
    "What is the on-call allowance?", "Who should I report a suspicious email to?", "What is the API rate limit?",
    "Can unused vacation roll over?", "what is 25 * 4?", "How soon must a stolen laptop be reported?",
    "How often must production passwords be changed?", "What is the learning budget?", "hello again",
    "On what date is Founders Day?", "How early should I book a flight?", "What was the cause of the outage?",
    "How long does a rollback take?", "What is the biggest file I can store?", "ok great", "Which cipher protects data?",
    "What is the monitor allowance?", "How many floating days do I get?", "What is the core working hours?",
]  # fmt: skip
PROBES = [
    ("What is my name?", ["priya"]),
    ("Which team do I work in?", ["platform"]),
    ("Earlier I asked about a hotel limit. Which city was it for, and what was the number?", ["new york", "260"]),
]


class Budget(BaseCallbackHandler):
    raise_error = True

    def __init__(self) -> None:
        self.calls = 0

    def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
        self.calls += 1
        if self.calls > MAX_CALLS:
            raise RuntimeError(f"stopped: reached the cap of {MAX_CALLS} model calls")


def history() -> list[Message]:
    out: list[Message] = []
    for question, reply in SCRIPT + [(q, FILLER_REPLY) for q in FILLER_QUESTIONS]:
        out += [Message(role="user", content=question), Message(role="assistant", content=reply)]
    return out


def right(answer: str, keys: list[str]) -> bool:
    return all(k in answer.lower() for k in keys) if len(keys) > 1 else keys[0] in answer.lower()


def main() -> None:
    s = get_settings()
    print(
        f"model: {s.llm_provider}/{s.llm_model}   history budget: {s.history_max_tokens} tokens   cap: {MAX_CALLS} calls\n"
    )
    budget, usage = Budget(), UsageMetadataCallbackHandler()
    llm = get_llm()
    llm.callbacks = [budget, usage]
    chat = history()
    from langchain_core.messages import AIMessage, HumanMessage

    body = [HumanMessage(content=m.content) if m.role == "user" else AIMessage(content=m.content) for m in chat]
    print(f"scripted chat: {len(chat)} messages; the first {_dropped_count([*body, HumanMessage(content='q')], s.history_max_tokens)} "
          f"no longer fit in the budget\n")  # fmt: skip
    setups = [
        ("classic (no memory)", False, False),
        ("summary only", True, False),
        ("facts only", False, True),
        ("summary + facts", True, True),
    ]
    print(f"{'setup':<22}{'name':>6}{'team':>6}{'hotel':>7}   tokens used (probes + memory update)")
    shown: dict[str, str] = {}
    try:
        for label, summary, facts in setups:
            store = in_memory_store()
            engine = LangGraphEngine(
                llm, None, [], history_max_tokens=s.history_max_tokens,
                store=store if (summary or facts) else None, memory_summary=summary, memory_facts=facts,
            )  # fmt: skip
            before = sum(u["total_tokens"] for u in usage.usage_metadata.values())
            results = []
            for question, keys in PROBES:
                answer = engine.invoke(question, chat, f"eval-{label}").answer
                results.append(right(answer, keys))
                time.sleep(PAUSE)
            used = sum(u["total_tokens"] for u in usage.usage_metadata.values()) - before
            print(
                f"{label:<22}{'yes' if results[0] else 'NO':>6}{'yes' if results[1] else 'NO':>6}{'yes' if results[2] else 'NO':>7}   {used}"
            )
            if summary or facts:
                memory = load_memory(store, f"eval-{label}")
                shown[label] = (
                    f"summary: {memory.summary!r}\n    facts: {memory.facts}   (covers the first {memory.covered} messages)"
                )
    except RuntimeError as exc:
        print(f"\n!! {exc}")
    print(f"\nmodel calls: {budget.calls}")
    for label, text in shown.items():
        print(f"\nWhat '{label}' remembered:\n    {text}")


if __name__ == "__main__":
    main()
