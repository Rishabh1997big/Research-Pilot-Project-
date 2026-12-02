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

    def __post_init__(self) -> None:
        if not self.model_name.strip():
            raise ValueError("The judge needs its model name: it is part of the cache key and saved with results")
        self.cache_dir = Path(self.cache_dir)
        self._next_call_at = 0.0
        self._lock = threading.Lock()
        self._local = threading.local()
        self._rate_limited_in_a_row = 0

    @property
    def last_error(self) -> str | None:
        """Why this thread's last ask() returned None (per thread: parallel callers never see each other's reason)."""
        return getattr(self._local, "last_error", None)

    @last_error.setter
    def last_error(self, value: str | None) -> None:
        self._local.last_error = value

    @classmethod
    def from_provider(cls, provider_name: str | None = None, **kwargs: Any) -> Judge:
        """A judge on ONE model (temperature 0), with no fallback to the other provider: every answer must come from
        the model whose name is saved with the scores. The default is the app's active provider (LLM_PROVIDER). When
        that model fails, the question fails soft and a later run asks again. Needs keys: scripts only, never tests."""
        from app.config import settings
        from app.llm import provider

        name = provider_name or provider.active_provider(settings)
        llm = provider.get_chat_model(name, temperature=0.0, cfg=settings)
        return cls(llm=llm, model_name=provider.model_key_for(name, settings), **kwargs)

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
            answered_by = reply_model(reply)
            if answered_by and not same_model(answered_by, self.model_name):
                # e.g. a fallback model answered: its verdict must not be saved under the judge's name
                reason = f"answered by {answered_by}, not the judge model {self.model_name}"
                break
            text = _reply_text(reply)
            try:
                answer = schema.model_validate(extract_json(text))
            except (ValidationError, ValueError, TypeError) as exc:
                reason = f"invalid answer: {_summary(exc)}"
                history += [*([reply] if isinstance(reply, BaseMessage) else []), _retry_note(reason)]
                continue
            self._write_cache(kind, key, prompt_version, answer)
            self._rate_limited_in_a_row = 0  # a success: the provider answers again
            return answer
        return self._fail(kind, prompt_version, key, reason)

    def complete(self, kind: str, prompt_version: str, prompt: str) -> str | None:
        """Plain text for a prompt someone else wrote and parses (RAGAS): the same cache, call cap, pacing and model
        check as ask(), but no schema. None (with `last_error`) when the AI call failed or another model answered."""
        if not KIND.match(kind):
            raise ValueError(f"Judge kind {kind!r}: lowercase letters, digits and '_' only")
        self.last_error = None
        key = cache_key(kind, prompt_version, self.model_name, prompt)
        path = self._path(kind, key)
        if path.exists():
            try:
                text = json.loads(path.read_text(encoding="utf-8"))["text"]
                if isinstance(text, str):
                    with self._lock:
                        self.stats.cache_hits += 1
                    return text
            except (OSError, ValueError, KeyError, TypeError):
                pass  # a damaged entry: ask again
        self._before_call()
        try:
            reply = self.llm.invoke([HumanMessage(prompt)])
        except Exception as exc:
            return self._fail(kind, prompt_version, key, f"AI call failed ({type(exc).__name__})")
        answered_by = reply_model(reply)
        if answered_by and not same_model(answered_by, self.model_name):
            return self._fail(kind, prompt_version, key,
                              f"answered by {answered_by}, not the judge model {self.model_name}")  # fmt: skip
        text = _reply_text(reply)
        self._rate_limited_in_a_row = 0  # a success: the provider answers again
        entry = {"kind": kind, "prompt_version": prompt_version, "model": self.model_name, "text": text}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, json.dumps(entry, ensure_ascii=False, indent=2))
        except OSError as exc:
            logger.warning("Could not cache a judge answer: %s", type(exc).__name__)
        return text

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
            self._rate_limited_in_a_row = self._rate_limited_in_a_row + 1 if is_rate_limit(reason) else 0
            stop = self._rate_limited_in_a_row >= RATE_LIMITS_TO_STOP
        self.last_error = f"judge {kind} ({prompt_version}): {reason}"
        if stop:  # the provider's free limit, not a one-off: stop cleanly so the run can resume later
            raise JudgeLimitReached(
                f"The AI provider rate-limited {RATE_LIMITS_TO_STOP} judge calls in a row (a free-tier limit); "
                "save the run and resume later"
            )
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


RATE_LIMITS_TO_STOP = 3
RATE_LIMIT_SIGNS = ("ratelimit", "resourceexhausted", "429", "quota")


def is_rate_limit(reason: str) -> bool:
    """True when a failure reason names a provider rate limit or quota (the exception class is in the reason)."""
    flat = reason.lower().replace("_", "").replace(" ", "")
    return any(sign in flat for sign in RATE_LIMIT_SIGNS)


def reply_model(reply: Any) -> str:
    """The model a reply says it came from (LangChain's response_metadata), or "" when it does not say."""
    meta = getattr(reply, "response_metadata", None) or {}
    name = meta.get("model_name") or meta.get("model") or ""
    return str(name).removeprefix("models/")


def same_model(answered_by: str, model_name: str) -> bool:
    """True when the reply's model is the judge's model ("provider/model" or just "model" on either side)."""
    reported = answered_by.split("/", 1)[-1] if answered_by.startswith(("groq/", "gemini/")) else answered_by
    expected = model_name.split("/", 1)[-1] if model_name.startswith(("groq/", "gemini/")) else model_name
    return reported == expected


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
