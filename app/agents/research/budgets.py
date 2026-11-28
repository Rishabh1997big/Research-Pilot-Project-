"""RA2 / RA10: budgets, cancellation and the clock.

A RunBudget belongs to one run and one phase (start, after outline approval, after a change request). It counts the
expensive calls (LLM calls, searches, page fetches) against the per-run limits of the config and the wall time of the
phase against max_run_seconds:

    budget = budget_for(run_id, config)
    budget.spend("searches")        # raises BudgetExceeded when max_total_searches would be passed
    budget.check()                  # RunCancelled when cancellation was requested, BudgetExceeded when out of time

Budgets live in this process, keyed by run id; a new phase starts with start_phase(), which keeps the counts and
resets the clock. After a restart the counts are seeded from the run's metrics.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Protocol

from app.agents.research.config import ResearchConfig
from app.agents.research.errors import BudgetExceeded, RunCancelled

LIMITS = {"llm_calls": "max_llm_calls", "searches": "max_total_searches", "fetches": "max_total_fetches"}


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def time(self) -> float: ...
    def now(self) -> datetime: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def time(self) -> float:
        return time.time()

    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


SYSTEM_CLOCK = SystemClock()


class RunBudget:
    def __init__(
        self,
        run_id: str,
        config: ResearchConfig,
        clock: Clock | None = None,
        counts: dict[str, float] | None = None,
    ) -> None:
        self.run_id = run_id
        self.config = config
        self.clock = clock or SYSTEM_CLOCK
        self.started_at = self.clock.monotonic()
        self.counts: Counter[str] = Counter({k: int(v) for k, v in (counts or {}).items() if k in LIMITS})
        self._lock = threading.Lock()

    def spend(self, kind: str, amount: int = 1) -> None:
        """Count `amount` calls of `kind`; raises BudgetExceeded instead when that would pass the limit."""
        limit = getattr(self.config, LIMITS[kind])
        with self._lock:
            if self.counts[kind] + amount > limit:
                raise BudgetExceeded(message=f"The run reached its limit of {limit} {kind.replace('_', ' ')}.")
            self.counts[kind] += amount

    def elapsed(self) -> float:
        return self.clock.monotonic() - self.started_at

    def check(self, cancel_flag: bool | None = None) -> None:
        if cancel_flag or is_cancel_requested(self.run_id):
            raise RunCancelled()
        if self.elapsed() > self.config.max_run_seconds:
            raise BudgetExceeded(message="The run reached its time limit.")

    def out_of_time(self) -> bool:
        return self.elapsed() > self.config.max_run_seconds

    def exhausted(self) -> bool:
        """Out of time, or a per-run call limit is used up (a new section could not do anything)."""
        with self._lock:
            used_up = any(self.counts[kind] >= getattr(self.config, limit) for kind, limit in LIMITS.items())
        return used_up or self.out_of_time()


_budgets: dict[str, RunBudget] = {}
_cancelled: set[str] = set()
_lock = threading.Lock()


def budget_for(
    run_id: str, config: ResearchConfig, clock: Clock | None = None, counts: dict[str, float] | None = None
) -> RunBudget:
    """The run's current budget, created (starting now) if this process has none."""
    with _lock:
        budget = _budgets.get(run_id)
        if budget is None or budget.config is not config:
            budget = _budgets[run_id] = RunBudget(run_id, config, clock, counts)
        return budget


def start_phase(
    run_id: str,
    config: ResearchConfig,
    clock: Clock | None = None,
    counts: dict[str, float] | None = None,
    *,
    reset_counts: bool = False,
) -> RunBudget:
    """A fresh time budget for a new phase. Counts carry over from the previous budget (or `counts`), unless
    reset_counts: a change request gets its own call limits, so a long first run cannot starve every later change."""
    with _lock:
        previous = _budgets.get(run_id)
        if reset_counts:
            carried: dict[str, float] = {}
        else:
            carried = dict(previous.counts) if previous is not None else dict(counts or {})
        budget = _budgets[run_id] = RunBudget(run_id, config, clock, carried)
        return budget


def request_cancel(run_id: str) -> None:
    with _lock:
        _cancelled.add(run_id)


def clear_cancel(run_id: str) -> None:
    with _lock:
        _cancelled.discard(run_id)


def is_cancel_requested(run_id: str) -> bool:
    return run_id in _cancelled


def forget_run(run_id: str) -> None:
    with _lock:
        _budgets.pop(run_id, None)
        _cancelled.discard(run_id)
