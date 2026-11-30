"""E1 (B0): the evaluation's AI judge, with every answer cached so a re-run costs nothing (rule R4).

    judge = Judge()                                            # the team layer's model, temperature 0
    verdict = judge.ask("citation", "v1", prompt, SupportVerdict)
    verdict.value          # the validated answer, or None
    verdict.error          # why there is no value ("invalid answer", ...)
    verdict.cached         # True when it came from the cache (no AI call)
    judge.stats            # calls, cache hits, failures

- The cache key is sha256 of kind + prompt version + model name + prompt text, so a changed prompt (a new version) or
  another judge model never reuses an old answer. Only valid answers are cached, each with the prompt it answered, so
  a person can later check what the judge saw (E8).
- An invalid answer is retried once (told what was wrong), then the verdict has no value and a reason; the run goes on.
- Two things STOP a run instead (JudgeStop), so a resumable runner can save and exit cleanly: the call cap
  (JudgeLimitReached) and the AI being down or rate limited (JudgeUnavailable). Filling a run with nulls because the
  free quota ran out would make its numbers meaningless.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.agents.research.llm import PARSE_ERRORS, Throttle, extract_json, shared_throttle
from app.agents.research.llm import _retry_note as retry_note
from app.llm import provider
from app.llm.health import is_provider_error
from app.llm.pacing import PACER, estimate_tokens
from app.tools.cache import DiskCache
from eval.config import JUDGE_CACHE, JUDGE_RPM
from eval.prompts import JUDGE_SYSTEM

logger = logging.getLogger(__name__)

M = TypeVar("M", bound=BaseModel)
CACHE_HOURS = 24 * 365 * 10  # judge answers never expire; a new prompt version is a new key

__all__ = ["Judge", "JudgeLimitReached", "JudgeStats", "JudgeStop", "JudgeUnavailable", "Verdict", "cache_key"]


class JudgeStop(RuntimeError):
    """The run must stop now (and can be resumed later)."""


class JudgeLimitReached(JudgeStop):
    def __init__(self, cap: int) -> None:
        super().__init__(f"The judge reached its cap of {cap} AI calls; resume the run later.")


class JudgeUnavailable(JudgeStop):
    def __init__(self) -> None:
        super().__init__("The judge's AI model is down or rate limited; resume the run later.")


@dataclass
class Verdict(Generic[M]):
    value: M | None
    error: str | None = None
    cached: bool = False
    model: str = ""


@dataclass
class JudgeStats:
    calls: int = 0  # AI calls made (a retry counts)
    cache_hits: int = 0
    failures: int = 0  # questions left without a valid answer


@dataclass
class Judge:
    llm: Runnable | None = None  # None: the team layer's model at temperature 0
    model_name: str = ""  # part of the cache key; "" = read from the configured provider
    cache_dir: Path = JUDGE_CACHE
    max_calls: int | None = None
    throttle: Throttle | None = None
    stats: JudgeStats = field(default_factory=JudgeStats)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if not self.model_name:
            self.model_name = _configured_name(self.llm)
        self._cache = DiskCache(self.cache_dir, ttl_hours=CACHE_HOURS, mode="readwrite")

    def ask(self, kind: str, prompt_version: str, prompt: str, schema: type[M]) -> Verdict[M]:
        key = cache_key(kind, prompt_version, self.model_name, prompt)
        saved = self._cache.get(key)
        if isinstance(saved, dict) and "answer" in saved:
            try:
                value = schema.model_validate(saved["answer"])
                with self._lock:
                    self.stats.cache_hits += 1
                return Verdict(value, cached=True, model=str(saved.get("model", self.model_name)))
            except PARSE_ERRORS:
                pass  # an old answer that no longer fits the schema: ask again
        model = self.llm if self.llm is not None else provider.get_llm(temperature=0.0)
        history: list[BaseMessage] = [SystemMessage(JUDGE_SYSTEM), HumanMessage(prompt)]
        problem = "invalid answer"
        for _ in range(2):  # one retry
            self._take_call(model, history)
            try:
                reply = model.invoke(history)
            except Exception as exc:
                if is_provider_error(exc):
                    raise JudgeUnavailable() from exc
                logger.warning("Judge call refused: %s", type(exc).__name__)
                problem = "the AI refused the request"
                break
            text = getattr(reply, "text", None)
            text = text if isinstance(text, str) else str(getattr(reply, "content", reply))
            try:
                value = schema.model_validate(extract_json(text))
            except PARSE_ERRORS as exc:
                history += [reply, *retry_note(exc)] if isinstance(reply, BaseMessage) else retry_note(exc)
                continue
            answered = _answered_by(reply) or self.model_name
            entry = {"answer": value.model_dump(), "model": answered, "kind": kind, "version": prompt_version}
            self._cache.put(key, entry | {"prompt": prompt})  # the prompt is kept for the hand check (E8)
            return Verdict(value, model=answered)
        with self._lock:
            self.stats.failures += 1
        return Verdict(None, error=problem)

    def _take_call(self, model: Runnable, history: list[BaseMessage]) -> None:
        with self._lock:
            if self.max_calls is not None and self.stats.calls >= self.max_calls:
                raise JudgeLimitReached(self.max_calls)
            self.stats.calls += 1
        (self.throttle or shared_throttle(JUDGE_RPM)).acquire()
        if isinstance(model, BaseChatModel):
            PACER.take(provider.model_key(model), estimate_tokens(history))


def cache_key(kind: str, prompt_version: str, model_name: str, prompt: str) -> str:
    return hashlib.sha256("\x1f".join((kind, prompt_version, model_name, prompt)).encode("utf-8")).hexdigest()


def _configured_name(llm: Runnable | None) -> str:
    try:
        if isinstance(llm, BaseChatModel):
            return provider.model_key(llm)
        return provider.model_key_for(provider.active_provider())
    except Exception:  # an unconfigured provider: the name is only a label and a cache-key part
        return "unknown"


def _answered_by(reply: Any) -> str:
    meta = getattr(reply, "response_metadata", None) or {}
    name = str(meta.get("model_name") or meta.get("model") or "").removeprefix("models/")
    return name
