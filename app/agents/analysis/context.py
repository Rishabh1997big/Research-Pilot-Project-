"""D3: what one analysis run shares between its steps: the AI model, the warnings, and a fail-soft way to ask.

    ctx = AnalysisContext(llm=fake)            # llm None = the team layer's model (app.agents.analysis.llm)
    verdict = ctx.ask(prompt, SomeSchema)      # a validated answer, or None (never raises)
    ctx.warnings, ctx.requests, ctx.info.model

`ask` never raises (rule R5, fail soft):
- an unusable answer (invalid twice, or refused by the provider) returns None; the caller writes its own warning;
- the AI being down, rate limited or not set up returns None, records ONE warning for the whole run, and makes every
  later `ask` return None at once, so a run does not wait on a provider that is not there (`unavailable`).
`max_requests` caps the calls of one run (the smoke script uses it); past it `ask` returns None with one warning.
Steps may run in parallel (sections are judged side by side), so the counters and warnings are guarded by a lock.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import TypeVar

from langchain_core.runnables import Runnable
from pydantic import BaseModel

from app.agents.analysis.llm import CallInfo, LLMOutputError, LLMUnavailable, structured_call

logger = logging.getLogger(__name__)

CAP_WARNING = "The limit on AI calls for this run was reached, so parts of the analysis were skipped."
UNAVAILABLE_WARNING = "The AI model was not available, so parts of the analysis could not be made. Try again later."

M = TypeVar("M", bound=BaseModel)


@dataclass
class AnalysisContext:
    llm: Runnable | None = None  # None: the team layer's model at temperature 0
    info: CallInfo = field(default_factory=CallInfo)  # the model that really answered
    warnings: list[str] = field(default_factory=list)
    requests: int = 0  # structured calls made (each may include one retry)
    answered: int = 0  # structured calls that gave a usable answer
    unavailable: bool = False
    max_requests: int | None = None  # a hard cap on structured calls for this run (scripts); None = no cap
    capped: bool = False  # the cap was reached
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def ask(self, prompt: str, schema: type[M]) -> M | None:
        """The validated answer, or None when the AI could not give one (see the module docstring)."""
        if self.unavailable:
            return None
        with self._lock:
            capped = self.max_requests is not None and self.requests >= self.max_requests
            if not capped:
                self.requests += 1
        if capped:
            self.capped = True
            self.warn(CAP_WARNING)
            return None
        try:
            result = structured_call(prompt, schema, llm=self.llm, info=self.info)
        except LLMUnavailable:
            with self._lock:
                first = not self.unavailable
                self.unavailable = True
            if first:
                self.warn(UNAVAILABLE_WARNING)
            return None
        except LLMOutputError:
            return None
        except Exception as exc:  # anything unexpected in one call must not stop the analysis
            logger.warning("Analysis AI call failed unexpectedly: %s", type(exc).__name__)
            return None
        with self._lock:
            self.answered += 1
        return result

    @property
    def skipping(self) -> bool:
        """True once calls are no longer made (AI unavailable or cap reached): callers then add no warning of their
        own, because the run's one warning already says why."""
        return self.unavailable or self.capped

    def warn(self, message: str) -> None:
        with self._lock:
            if message not in self.warnings:
                self.warnings.append(message)
