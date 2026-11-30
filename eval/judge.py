"""E1 (B0): the AI judge: one validated JSON answer per question, cached by input hash, with a hard call cap.

    judge = Judge(llm, model_name="groq/openai/gpt-oss-120b")     # scripts: Judge.from_provider()
    answer = judge.ask("coverage", "coverage-v1", prompt_text, CoverageAnswer)
    if answer is None:
        topic.fail_metric("report_metrics", "coverage", judge.last_error)

- Cache: the key is sha256(kind, prompt_version, model_name, prompt). A hit makes NO AI call, so a re-run costs
  nothing; a changed prompt version or model misses. Only valid answers are cached.
- Calls: the same pattern as the research agent's structured_call: JSON taken from the reply, validated against the
  schema, one retry with the reason when invalid, temperature 0 (from_provider). Still invalid, or the AI call
  failed: ask() returns None and `last_error` / `failures` say why (fail soft).
- Limits: every AI call (a retry too) counts against `max_calls`; at the cap ask() raises JudgeLimitReached before
  calling, so a run can save and stop cleanly and resume later from the cache. Calls are paced to
  `calls_per_minute`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar

from langchain_core.messages import BaseMessage, HumanMessage
from pydantic import BaseModel, ValidationError

from app.agents.research.llm import extract_json
from eval.config import DEFAULT_CALLS_PER_MINUTE, DEFAULT_MAX_LLM_CALLS, JUDGE_CACHE_DIR
from eval.prompts import KIND
from eval.results import write_atomic

logger = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)


class ChatModel(Protocol):
    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any: ...


class JudgeLimitReached(RuntimeError):
    """The run's cap on judge AI calls is reached: save and stop; resume later (cached answers cost nothing)."""


@dataclass
class JudgeFailure:
    kind: str
    prompt_version: str
    key: str
    reason: str


@dataclass
class JudgeStats:
    calls: int = 0  # AI calls made (retries included)
    cache_hits: int = 0
    retries: int = 0
    failures: int = 0  # questions that ended with no valid answer

    def as_dict(self) -> dict[str, int]:
        return {"calls": self.calls, "cache_hits": self.cache_hits, "retries": self.retries, "failures": self.failures}


@dataclass
class Judge:
    llm: ChatModel
    model_name: str
    cache_dir: Path | str = JUDGE_CACHE_DIR
    max_calls: int = DEFAULT_MAX_LLM_CALLS
    calls_per_minute: int = DEFAULT_CALLS_PER_MINUTE
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    stats: JudgeStats = field(default_factory=JudgeStats)
    failures: list[JudgeFailure] = field(default_factory=list)
    last_error: str | None = None

    def __post_init__(self) -> None:
        if not self.model_name.strip():
            raise ValueError("The judge needs its model name: it is part of the cache key and saved with results")
        self.cache_dir = Path(self.cache_dir)
        self._next_call_at = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_provider(cls, **kwargs: Any) -> Judge:
        """A judge on the team's default model (app.llm, temperature 0). Needs keys: scripts only, never tests."""
        from app.llm import provider

        llm = provider.get_llm(temperature=0.0)
        return cls(llm=llm, model_name=provider.model_key(llm), **kwargs)

    # ---- the one public call ----

    def ask(self, kind: str, prompt_version: str, prompt: str, schema: type[M]) -> M | None:
        """The validated answer, from the cache when possible; None (with `last_error`) when no valid answer came."""
        if not KIND.match(kind):
            raise ValueError(f"Judge kind {kind!r}: lowercase letters, digits and '_' only")
        self.last_error = None
        key = cache_key(kind, prompt_version, self.model_name, prompt)
        cached = self._read_cache(kind, key, schema)
        if cached is not None:
            with self._lock:
                self.stats.cache_hits += 1
            return cached

        history: list[BaseMessage] = [HumanMessage(prompt)]
        reason = ""
        for attempt in range(2):  # the first answer and one retry
            if attempt:
                with self._lock:
                    self.stats.retries += 1
            self._before_call()
            try:
                reply = self.llm.invoke(history)
            except Exception as exc:  # the provider layer already retried rate limits and timeouts
                logger.warning("Judge %s call failed: %s", kind, type(exc).__name__)
                reason = f"AI call failed ({type(exc).__name__})"
                break
            text = _reply_text(reply)
            try:
                answer = schema.model_validate(extract_json(text))
            except (ValidationError, ValueError, TypeError) as exc:
                reason = f"invalid answer: {_summary(exc)}"
                history += [*([reply] if isinstance(reply, BaseMessage) else []), _retry_note(reason)]
                continue
            self._write_cache(kind, key, prompt_version, answer)
            return answer
        return self._fail(kind, prompt_version, key, reason)

    # ---- helpers ----

    def _before_call(self) -> None:
        """Count the call against the cap (refusing at the cap) and wait for the pacing."""
        with self._lock:
            if self.stats.calls >= self.max_calls:
                raise JudgeLimitReached(
                    f"Judge call cap reached ({self.max_calls} AI calls); save the run and resume later"
                )
            self.stats.calls += 1
            wait = 0.0
            if self.calls_per_minute > 0:
                now = self.clock()
                wait = max(self._next_call_at - now, 0.0)
                self._next_call_at = max(self._next_call_at, now) + 60.0 / self.calls_per_minute
        if wait > 0:
            self.sleep(wait)

    def _fail(self, kind: str, prompt_version: str, key: str, reason: str) -> None:
        with self._lock:
            self.stats.failures += 1
            self.failures.append(JudgeFailure(kind, prompt_version, key, reason))
        self.last_error = f"judge {kind} ({prompt_version}): {reason}"
        return None

    def _path(self, kind: str, key: str) -> Path:
        return Path(self.cache_dir) / kind / f"{key}.json"

    def _read_cache(self, kind: str, key: str, schema: type[M]) -> M | None:
        path = self._path(kind, key)
        if not path.exists():
            return None
        try:
            return schema.model_validate(json.loads(path.read_text(encoding="utf-8"))["answer"])
        except (OSError, ValueError, KeyError, TypeError, ValidationError):
            logger.warning("Ignoring an unreadable judge cache entry %s", path.name)
            return None  # a damaged entry or a changed schema: ask again

    def _write_cache(self, kind: str, key: str, prompt_version: str, answer: BaseModel) -> None:
        entry = {
            "kind": kind,
            "prompt_version": prompt_version,
            "model": self.model_name,
            "answer": answer.model_dump(mode="json"),
        }
        path = self._path(kind, key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, json.dumps(entry, ensure_ascii=False, indent=2))
        except OSError as exc:  # fail soft: the answer is still good, only the next run pays again
            logger.warning("Could not cache a judge answer: %s", type(exc).__name__)


def cache_key(kind: str, prompt_version: str, model_name: str, prompt: str) -> str:
    joined = "\x1f".join([kind, prompt_version, model_name, prompt])  # a separator no prompt part contains
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _reply_text(reply: Any) -> str:
    text = getattr(reply, "text", None)
    if isinstance(text, str):
        return text
    content = getattr(reply, "content", reply)
    return content if isinstance(content, str) else str(content)


def _retry_note(reason: str) -> HumanMessage:
    return HumanMessage(f"Your last reply was invalid: {reason}. Reply with valid JSON only.")


def _summary(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()[:3])
    return str(exc)[:200] or type(exc).__name__
