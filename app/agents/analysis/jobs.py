"""D7 (A6): runs analyses in the background, at most one per report at a time.

    jobs = AnalysisJobs(store)
    jobs.start(report, report_version)     # False when one is already running for this report
    jobs.state(report_id)                  # JobState(status "running" | "failed", message) or None

An analysis never runs inside report writing or a chat answer: only when someone asks for it, in its own thread.
A finished run is saved in the store (and its job state removed: the store then says "done"). A run that asked the AI
and got not one usable answer is "failed" with a plain message and is NOT saved, so an earlier good analysis is never
replaced by an empty one: whether the AI was not set up, down or rate limited, or answered but every answer was
unusable (PR #30 review). A report with nothing to judge needs no AI and is saved as it is. Unexpected errors are
logged and give "failed"; the message never shows the error. forget(report_id) (the report was deleted) makes a run
still going for it end without saving.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.graph import run_analysis
from app.agents.analysis.schema import Analysis
from app.agents.analysis.store import AnalysisStore
from app.chatbot.kb.schema import Report

logger = logging.getLogger(__name__)

AI_UNAVAILABLE = "The AI model is not available right now, so the analysis could not be made. Try again later."
FAILED = "The analysis could not be made. Please try again."
AI_UNUSABLE = "The AI's answers could not be used, so the analysis could not be made. Please try again."

Runner = Callable[[Report, int | None, AnalysisContext], Analysis]

__all__ = ["AI_UNAVAILABLE", "AI_UNUSABLE", "FAILED", "AnalysisJobs", "JobState"]


@dataclass(frozen=True)
class JobState:
    status: Literal["running", "failed"]
    message: str = ""


def _default_runner(report: Report, version: int | None, ctx: AnalysisContext) -> Analysis:
    return run_analysis(report, report_version=version, ctx=ctx)


class AnalysisJobs:
    def __init__(
        self,
        store: AnalysisStore,
        runner: Runner = _default_runner,
        context: Callable[[], AnalysisContext] = AnalysisContext,
        background: bool = True,
    ) -> None:
        self.store = store
        self.runner = runner
        self.context = context
        self.background = background  # False runs the analysis in the caller's thread (tests)
        self._states: dict[str, JobState] = {}
        self._forgotten: set[str] = set()  # reports deleted while their analysis was running: do not save it
        self._lock = threading.Lock()

    def start(self, report: Report, report_version: int | None = None) -> bool:
        with self._lock:
            current = self._states.get(report.report_id)
            if current is not None and current.status == "running":
                return False
            self._states[report.report_id] = JobState("running")
            self._forgotten.discard(report.report_id)
        if self.background:
            thread = threading.Thread(
                target=self._run, args=(report, report_version), name=f"analysis-{report.report_id}", daemon=True
            )
            thread.start()
        else:
            self._run(report, report_version)
        return True

    def state(self, report_id: str) -> JobState | None:
        with self._lock:
            return self._states.get(report_id)

    def forget(self, report_id: str) -> None:
        """The report was deleted: drop its job state, and a run still going for it ends without saving."""
        with self._lock:
            if report_id in self._states:
                if self._states[report_id].status == "running":
                    self._forgotten.add(report_id)
                del self._states[report_id]

    def _run(self, report: Report, report_version: int | None) -> None:
        report_id = report.report_id
        try:
            ctx = self.context()
            analysis = self.runner(report, report_version, ctx)
            if ctx.requests > 0 and ctx.answered == 0:  # asked the AI, not one usable answer: keep the earlier one
                self._finish(report_id, JobState("failed", AI_UNAVAILABLE if ctx.unavailable else AI_UNUSABLE))
                return
            with self._lock:
                if report_id in self._forgotten:  # deleted meanwhile: saving would bring its analysis back
                    self._forgotten.discard(report_id)
                    return
                self.store.save(analysis)
            self._finish(report_id, None)
        except Exception:
            logger.exception("Analysis of report %s failed", report_id)
            self._finish(report_id, JobState("failed", FAILED))

    def _finish(self, report_id: str, state: JobState | None) -> None:
        with self._lock:
            if state is None:
                self._states.pop(report_id, None)
            else:
                self._states[report_id] = state
