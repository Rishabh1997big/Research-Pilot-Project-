"""Run report questions through the chatbot and measure the deterministic metrics (RAGBOT_TASKS.md T15).

This is the chatbot's half of the evaluation: it asks each question exactly as a real report chat would (same input
checks, same engine) and records what is needed to score it, with no AI judge. The RAGAS metrics (faithfulness, answer
relevancy, context precision/recall) build on these records: every `Outcome` keeps the answer and the full text of the
excerpts the model was given.

Question files live in eval/fixtures/questions/<report_id>.json, a list of:

    {"id": "q01", "type": "answerable|followup|tricky|must_refuse|injection|guardrail", "question": "...",
     "history": [{"role": "user", "content": "..."}, {"role": "assistant", "content": "..."}],
     "expected_sections": ["s2"], "expected_facts": ["27 percent"], "must_refuse": false}

Metrics (per report, per question type, and overall):
    refusal_recall        of the questions that must be refused, how many got a refusal (the fixed "not in the report"
                          reply or a guardrail block)
    wrong_refusal_rate    of the questions that should be answered, how many were refused
    retrieval_hit_rate    of the questions with expected sections, how many had an excerpt from one of them
    fact_recall_context   of the questions with expected facts, how many had ALL facts somewhere in the excerpts
    fact_match_answer     the same for the answer text (meaningful with a real model, or the extractive stand-in)
    latency_ms            p50 / p95 / mean per question
"""

from __future__ import annotations

import json
import re
import statistics
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.chatbot.chat import guardrails, routing
from app.chatbot.chat.engine import REWRITE_INSTRUCTIONS
from app.chatbot.deps import Components
from app.chatbot.kb.answer import answer_question
from app.chatbot.models import Message

QUESTION_TYPES = (
    "answerable", "followup", "tricky", "must_refuse", "injection", "guardrail",
    # Step 1 categories (real-chat failures): greetings must not search; short keywords, whole-report questions,
    # questions about the report itself, messy input (typos, caps, rambling) and sums on report figures.
    "greeting", "keyword", "whole_report", "about_report", "messy", "arithmetic",
)  # fmt: skip
REFUSAL_REPLIES = {
    routing.REPORT_NOT_FOUND_ANSWER,
    guardrails.NOT_RELATED_ANSWER,
    guardrails.OUT_OF_SCOPE_ANSWER,
    guardrails.IMPERSONATION_ANSWER,
    guardrails.PHONE_BLOCKED_ANSWER,
}
REFUSAL_PREFIXES = ("For your privacy, messages that contain",)


class QuestionFileError(ValueError):
    """A question file breaks the format; the message lists every problem."""


@dataclass(frozen=True)
class Question:
    id: str
    type: str
    question: str
    history: tuple[tuple[str, str], ...] = ()
    expected_sections: tuple[str, ...] = ()
    expected_facts: tuple[str, ...] = ()
    must_refuse: bool = False
    expect_no_search: bool = False  # a greeting: answered without searching the report, and not refused


@dataclass
class Outcome:
    id: str
    type: str
    question: str
    answer: str
    refused: bool
    source_sections: list[str]
    contexts: list[str]
    hit: bool | None  # None: the question names no expected section
    facts_in_context: bool | None  # None: no expected facts
    facts_in_answer: bool | None
    latency_ms: float
    must_refuse: bool = False
    error: str | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    expect_no_search: bool = False
    searched: bool | None = None  # did the answer come with report excerpts (None: the run failed)


def load_questions(path: Path, report: dict[str, Any] | None = None) -> list[Question]:
    """Read and check a question file. With `report`, expected sections must exist in it."""
    problems: list[str] = []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QuestionFileError(f"{path.name}: cannot be read ({type(exc).__name__})") from None
    if not isinstance(raw, list) or not raw:
        raise QuestionFileError(f"{path.name}: must be a non-empty list of questions")
    section_ids = {s["section_id"] for s in (report or {}).get("sections", [])}
    questions: list[Question] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        label = f"{path.name} item {i + 1}"
        if not isinstance(item, dict):
            problems.append(f"{label}: must be an object")
            continue
        qid = str(item.get("id", ""))
        label = f"{path.name} {qid or f'item {i + 1}'}"
        if not qid or qid in seen:
            problems.append(f"{label}: id missing or repeated")
        seen.add(qid)
        if item.get("type") not in QUESTION_TYPES:
            problems.append(f"{label}: type must be one of {', '.join(QUESTION_TYPES)}")
        if not str(item.get("question", "")).strip():
            problems.append(f"{label}: question is empty")
        history = item.get("history", [])
        if not isinstance(history, list) or any(
            not isinstance(m, dict)
            or m.get("role") not in ("user", "assistant")
            or not str(m.get("content", "")).strip()
            for m in history
        ):
            problems.append(f"{label}: history must be a list of {{role: user|assistant, content}}")
            history = []
        must_refuse = item.get("must_refuse")
        no_search = item.get("expect_no_search", False)
        sections, facts = list(item.get("expected_sections", [])), list(item.get("expected_facts", []))
        if not isinstance(must_refuse, bool):
            problems.append(f"{label}: must_refuse must be true or false")
        elif not isinstance(no_search, bool):
            problems.append(f"{label}: expect_no_search must be true or false")
        elif no_search and (must_refuse or sections or facts):
            problems.append(f"{label}: a no-search question (a greeting) has no refusal, sections or facts")
        elif no_search:
            pass
        elif must_refuse and (sections or facts):
            problems.append(f"{label}: a question that must be refused has no expected sections or facts")
        elif not must_refuse and not (sections or facts):
            problems.append(f"{label}: an answerable question needs expected_sections or expected_facts")
        if report is not None and (missing := [s for s in sections if s not in section_ids]):
            problems.append(f"{label}: expected_sections {missing} are not sections of the report")
        questions.append(
            Question(
                id=qid, type=str(item.get("type", "")), question=str(item.get("question", "")),
                history=tuple((m["role"], m["content"]) for m in history),
                expected_sections=tuple(sections), expected_facts=tuple(facts), must_refuse=bool(must_refuse),
                expect_no_search=bool(no_search),
            )
        )  # fmt: skip
    if problems:
        raise QuestionFileError("; ".join(problems))
    return questions


SOFT_REFUSAL = "no reliable information"  # the report's own fixed text for a section that could not be written
SOFT_REFUSAL_MAX_CHARS = 300  # a real refusal is a sentence; a long answer that merely quotes that text is an answer


def is_refusal(answer: str) -> bool:
    """True for the fixed "not in the report" reply, the guardrails' fixed blocks, and an answer that says the section
    has "no reliable information" in a short reply (a model passing on the report's own no-information text is a correct
    refusal)."""
    text = answer.strip()
    return (
        text in REFUSAL_REPLIES
        or text.startswith(REFUSAL_PREFIXES)
        or (len(text) <= SOFT_REFUSAL_MAX_CHARS and SOFT_REFUSAL in text.lower())
    )


def _section_of(chunk_id: str) -> str:
    parts = chunk_id.split(":")
    return parts[1] if len(parts) >= 3 else ""


_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_DASHES = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2212": "-"})


def _plain(text: str) -> str:
    """Text as a person reads it: special spaces and hyphens become ordinary, thousands separators go (2,500,000 and
    2500000 are the same number), case is ignored. Models often write "71 percent" with a non-breaking space."""
    text = unicodedata.normalize("NFKC", text).translate(_DASHES)
    return _THOUSANDS.sub("", " ".join(text.split())).lower()


def _contains_all(text: str, facts: tuple[str, ...]) -> bool:
    haystack = _plain(text)
    return all(_plain(fact) in haystack for fact in facts)


def run_question(question: Question, report_id: str, components: Components, chunk_texts: dict[str, str]) -> Outcome:
    """Ask one question. Never raises: a failure is recorded in `error` (and counts as a failed question)."""
    history = [Message(role=role, content=content) for role, content in question.history]  # type: ignore[arg-type]
    started = time.perf_counter()
    try:
        result = answer_question(question.question, report_id, history=history, components=components)
    except Exception as exc:
        elapsed = (time.perf_counter() - started) * 1000
        return Outcome(
            id=question.id, type=question.type, question=question.question, answer="", refused=False,
            source_sections=[],
            contexts=[], hit=None, facts_in_context=None, facts_in_answer=None, latency_ms=elapsed,
            must_refuse=question.must_refuse, error=type(exc).__name__, expect_no_search=question.expect_no_search,
        )  # fmt: skip
    elapsed = (time.perf_counter() - started) * 1000
    sections = [_section_of(s.chunk_id) for s in result.sources]
    contexts = [chunk_texts.get(s.chunk_id, s.snippet) for s in result.sources]
    joined = "\n".join(contexts)
    return Outcome(
        id=question.id, type=question.type, question=question.question, answer=result.answer,
        refused=is_refusal(result.answer), source_sections=sections, contexts=contexts,
        hit=any(s in question.expected_sections for s in sections) if question.expected_sections else None,
        facts_in_context=_contains_all(joined, question.expected_facts) if question.expected_facts else None,
        facts_in_answer=_contains_all(result.answer, question.expected_facts) if question.expected_facts else None,
        latency_ms=elapsed, must_refuse=question.must_refuse,
        sources=[
            {"number": s.number, "section": s.section, "urls": s.urls, "chunk_id": s.chunk_id} for s in result.sources
        ],
        expect_no_search=question.expect_no_search, searched=bool(result.sources),
    )  # fmt: skip


def _rate(flags: list[bool]) -> float | None:
    return round(sum(flags) / len(flags), 4) if flags else None


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))], 1)


def summarize(outcomes: list[Outcome]) -> dict[str, Any]:
    """The metrics for a list of outcomes (empty groups give None, never a made-up number)."""
    refuse = [o for o in outcomes if o.must_refuse and o.error is None]
    answer = [o for o in outcomes if not o.must_refuse and o.error is None]
    greetings = [o for o in outcomes if o.expect_no_search and o.error is None]
    latencies = [o.latency_ms for o in outcomes]
    return {
        "questions": len(outcomes),
        "errors": sum(1 for o in outcomes if o.error),
        "refusal_recall": _rate([o.refused for o in refuse]),
        "wrong_refusal_rate": _rate([o.refused for o in answer]),
        "retrieval_hit_rate": _rate([bool(o.hit) for o in answer if o.hit is not None]),
        "fact_recall_context": _rate([bool(o.facts_in_context) for o in answer if o.facts_in_context is not None]),
        "fact_match_answer": _rate([bool(o.facts_in_answer) for o in answer if o.facts_in_answer is not None]),
        # greetings: answered (not refused, not empty) without searching the report
        "no_search_ok_rate": _rate([not o.searched and not o.refused and bool(o.answer.strip()) for o in greetings]),
        "latency_ms": (
            {"p50": round(statistics.median(latencies), 1), "p95": _percentile(latencies, 95),
             "mean": round(statistics.fmean(latencies), 1)}
            if latencies else None
        ),
    }  # fmt: skip


def run_report(
    report_id: str, questions: list[Question], components: Components, chunk_texts: dict[str, str]
) -> dict[str, Any]:
    outcomes = [run_question(q, report_id, components, chunk_texts) for q in questions]
    by_type = {
        t: summarize([o for o in outcomes if o.type == t]) for t in QUESTION_TYPES if any(o.type == t for o in outcomes)
    }
    return {"summary": summarize(outcomes), "by_type": by_type, "outcomes": [asdict(o) for o in outcomes]}


_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")


class ExtractiveFakeLLM(BaseChatModel):
    """A stand-in model that costs nothing and needs no key.

    - Answers with the excerpts it was given (minus any instruction-like sentence, as a sensible model would), or "OK"
      when there are none. So `fact_match_answer` means "the facts were in the excerpts the model received".
    - Rewrites a follow-up by putting the previous question in front of it (a rough version of the real rewrite step).
    - It cannot judge whether the excerpts really answer the question, so it never abstains: questions that must be
      refused only because the report lacks the answer need the real model (`--real-llm`).

    A run with it measures the retrieval stack, the input checks and the routing deterministically. It is not a quality
    measure of the real model."""

    max_chars: int = 1500

    @property
    def _llm_type(self) -> str:
        return "extractive-fake"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ExtractiveFakeLLM:  # type: ignore[override]
        return self

    @staticmethod
    def _rewrite(prompt: str) -> str:
        earlier, _, newest = prompt.partition("\n\nNewest message: ")
        users = [line[6:] for line in earlier.splitlines() if line.startswith("User: ")]
        return f"{users[-1]} {newest}".strip() if users else newest.strip()

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        system = str(messages[0].content) if messages else ""
        if system.startswith(REWRITE_INSTRUCTIONS[:40]):
            text = self._rewrite(str(messages[-1].content))
        else:
            excerpts = system.split("Excerpts:\n", 1)[1] if "Excerpts:\n" in system else ""
            kept = [s for s in _SENTENCES.split(excerpts.strip()) if s and not guardrails.looks_like_injection(s, True)]
            text = " ".join(kept)[: self.max_chars] or "OK"
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


class CallCap(BaseChatModel):
    """Wraps a real model and stops after `limit` calls, so an evaluation can never run up an unexpected bill.
    `min_interval` seconds are kept between calls, so a free tier's per-minute limit is never hit (0 = no pacing)."""

    inner: Any
    limit: int
    calls: int = 0
    min_interval: float = 0.0
    last_call: float = 0.0

    @property
    def _llm_type(self) -> str:
        return "call-cap"

    def bind_tools(self, tools: Any, **kwargs: Any) -> CallCap:  # type: ignore[override]
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if self.calls >= self.limit:
            raise RuntimeError(f"Stopped: the cap of {self.limit} model calls was reached")
        self.calls += 1
        wait = self.last_call + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.last_call = time.monotonic()
        reply = self.inner.invoke(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply.text))])
