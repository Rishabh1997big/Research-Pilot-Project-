"""D7 (A6): the analysis API. Mounted in app/api/main.py behind the access guard (owner-only with ACCOUNTS_REQUIRED).

    POST /api/analysis/{report_id}  -> 202 {"status": "running"}; the analysis runs in a background thread.
                                       409 E_ANALYSIS_RUNNING when one is already running for that report.
    GET  /api/analysis/{report_id}  -> {"status": "running" | "done" | "failed", "analysis": {...} | null,
                                        "stale": bool, "message": str}
                                       404 E_ANALYSIS_NOT_FOUND when there is no analysis and none is running.
Both read the report from the chatbot's ReportRegistry (app.state.report_registry): an unknown report is
404 E_REPORT_NOT_FOUND, the same reply the access guard gives for someone else's report. "stale" is true when the
report's sections changed since the analysis (report_hash differs); the web app then offers to run it again.

The analysis only runs when someone asks for it, in its own thread: never inside report writing or a chat answer.

A run in which no AI call got an answer (an outage, a missing key) saves nothing: every result would be
"insufficient", and that must not replace an earlier good analysis. The run ends "failed" with a plain message, and
GET still returns the earlier analysis. Deleting a report (or its account) deletes its analysis (forget_analysis,
called by the report registry).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from langchain_core.runnables import Runnable

from app.agents.analysis.graph import run_analysis
from app.agents.analysis.input import is_fixed_text
from app.agents.analysis.llm import CallInfo
from app.agents.analysis.store import AnalysisStore, default_store, is_stale
from app.chatbot.kb.registry import ReportNotFoundError
from app.chatbot.kb.schema import Report, ReportValidationError

logger = logging.getLogger(__name__)

E_REPORT_NOT_FOUND = "E_REPORT_NOT_FOUND"
E_ANALYSIS_NOT_FOUND = "E_ANALYSIS_NOT_FOUND"
E_ANALYSIS_RUNNING = "E_ANALYSIS_RUNNING"
REPORT_NOT_FOUND_MESSAGE = "That report does not exist."  # the access guard's wording, so both replies match
RUNNING_MESSAGE = "The analysis is running. This usually takes under a minute."
FAILED_MESSAGE = "The analysis could not be completed. Please try again."
NO_AI_MESSAGE = (
    "The AI service did not answer, so the analysis was not updated. Any earlier analysis is kept. "
    "Please try again later."
)


class AnalysisNotUpdated(Exception):
    """A run that must not be saved; `message` is safe to show."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


router = APIRouter(prefix="/api/analysis", tags=["analysis"])


class AnalysisJobs:
    """The analyses running in background threads, and the last failure per report (thread-safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[str, threading.Thread] = {}
        self._failed: dict[str, str] = {}

    def start(self, report_id: str, work: Callable[[], None]) -> bool:
        """Start `work` in a thread; False (nothing started) when one is already running for this report."""
        with self._lock:
            if report_id in self._running:
                return False
            self._failed.pop(report_id, None)
            thread = threading.Thread(
                target=self._run, args=(report_id, work), name=f"analysis-{report_id}", daemon=True
            )
            self._running[report_id] = thread
        thread.start()
        return True

    def _run(self, report_id: str, work: Callable[[], None]) -> None:
        try:
            work()
        except AnalysisNotUpdated as exc:
            logger.warning("Analysis of report %s not saved: %s", report_id, exc.message)
            with self._lock:
                self._failed[report_id] = exc.message
        except Exception:
            logger.exception("Analysis of report %s failed", report_id)
            with self._lock:
                self._failed[report_id] = FAILED_MESSAGE
        finally:
            with self._lock:
                self._running.pop(report_id, None)

    def state(self, report_id: str) -> tuple[str | None, str]:
        """("running", message), ("failed", message) or (None, "")."""
        with self._lock:
            if report_id in self._running:
                return "running", RUNNING_MESSAGE
            if report_id in self._failed:
                return "failed", self._failed[report_id]
            return None, ""

    def wait(self, report_id: str, timeout: float = 10.0) -> None:
        """Block until the report's analysis thread ends (tests and scripts)."""
        with self._lock:
            thread = self._running.get(report_id)
        if thread is not None:
            thread.join(timeout)


JOBS = AnalysisJobs()


def get_jobs() -> AnalysisJobs:
    return JOBS


def get_store() -> AnalysisStore:
    return default_store()


def forget_analysis(report_id: str) -> None:
    """Delete the report's analysis (the report registry calls this after deleting the report)."""
    get_store().delete(report_id)


def report_version(request: Request, report_id: str) -> int | None:
    """The report's version from the research run (the registry's copy has none); None when it cannot be read."""
    try:
        from app.api.research import get_runner  # here, not at the top: app.api.research imports this module

        factory = request.app.dependency_overrides.get(get_runner, get_runner)
        data = factory().report(report_id)
        version = data.get("version") if isinstance(data, dict) else None
        return version if isinstance(version, int) and not isinstance(version, bool) else None
    except Exception:  # a report sent straight to the chatbot has no research run: no version, not an error
        return None


def needs_ai(report: Report) -> bool:
    """True when some section has text to judge (an all-empty report is analysed without any AI call)."""
    return any(not is_fixed_text(section.text) for section in report.sections)


def get_analysis_llm() -> Runnable | None:
    """The AI model for analyses: None means the team layer's default (tests put a fake model here)."""
    return None


def _report(request: Request, report_id: str) -> Report:
    registry = getattr(request.app.state, "report_registry", None)
    try:
        if registry is None:
            raise ReportNotFoundError(report_id)
        return registry.get(report_id)
    except (ReportNotFoundError, ReportValidationError):
        raise HTTPException(404, detail={"code": E_REPORT_NOT_FOUND, "message": REPORT_NOT_FOUND_MESSAGE}) from None


@router.post("/{report_id}", status_code=202)
def start_analysis(
    report_id: str,
    request: Request,
    jobs: AnalysisJobs = Depends(get_jobs),
    store: AnalysisStore = Depends(get_store),
    llm: Runnable | None = Depends(get_analysis_llm),
) -> dict[str, str]:
    report = _report(request, report_id)
    version = report_version(request, report_id)

    def work() -> None:
        info = CallInfo()
        analysis = run_analysis(report, llm=llm, report_version=version, info=info)
        if needs_ai(report) and not info.models:  # no AI call got an answer: keep any earlier analysis
            raise AnalysisNotUpdated(NO_AI_MESSAGE)
        store.save(analysis)

    if not jobs.start(report_id, work):
        message = "An analysis of this report is already running. Please wait for it to finish."
        raise HTTPException(409, detail={"code": E_ANALYSIS_RUNNING, "message": message})
    return {"status": "running"}


@router.get("/{report_id}")
def get_analysis(
    report_id: str,
    request: Request,
    jobs: AnalysisJobs = Depends(get_jobs),
    store: AnalysisStore = Depends(get_store),
) -> dict[str, Any]:
    report = _report(request, report_id)
    state, message = jobs.state(report_id)
    saved = store.load(report_id)
    if state is None and saved is None:
        message = "This report has not been analysed yet."
        raise HTTPException(404, detail={"code": E_ANALYSIS_NOT_FOUND, "message": message})
    return {
        "status": state or "done",
        "analysis": saved.model_dump() if saved is not None else None,
        "stale": bool(saved is not None and is_stale(saved, report)),
        "message": message,
    }
