"""D7 (A6): the analysis API. Owner-only when accounts are on (mounted with the access guard in app/api/main.py).

    POST /api/analysis/{report_id}   start an analysis in the background -> 202 {"status": "running"}
                                     409 E_ANALYSIS_RUNNING when one is already running for this report
    GET  /api/analysis/{report_id}   {"status": "running" | "done" | "failed", "analysis": {...} | null,
                                      "stale": bool, "message": str | null}
                                     404 E_ANALYSIS_NOT_FOUND when it has never been analysed

The report is the one the report page shows: the research run's report when there is a run with this id, otherwise
the report saved in the chatbot's report registry (a report added without a run). Unknown report: 404
E_REPORT_NOT_FOUND; a report still being written: 409 E_REPORT_NOT_READY. "stale" is true when the report's sections
changed after the analysis was made (report_hash differs). A failed run keeps the last good analysis.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.agents.analysis.graph import report_hash
from app.agents.analysis.jobs import AnalysisJobs
from app.agents.analysis.store import SAFE_ID, AnalysisStore, InvalidReportId
from app.agents.research.errors import E_RUN_NOT_FOUND, ResearchError
from app.agents.research.runner import WORKING, ResearchRunner
from app.api.research import get_runner
from app.chatbot.kb.schema import Report, ReportValidationError, parse_report

logger = logging.getLogger(__name__)

E_REPORT_NOT_FOUND = "E_REPORT_NOT_FOUND"
E_REPORT_NOT_READY = "E_REPORT_NOT_READY"
E_REPORT_INVALID = "E_REPORT_INVALID"
E_ANALYSIS_RUNNING = "E_ANALYSIS_RUNNING"
E_ANALYSIS_NOT_FOUND = "E_ANALYSIS_NOT_FOUND"
MESSAGES = {
    E_REPORT_NOT_FOUND: "That report does not exist.",
    E_REPORT_NOT_READY: "The report is still being written. Try again when it is finished.",
    E_REPORT_INVALID: "This report cannot be analysed.",
    E_ANALYSIS_RUNNING: "An analysis of this report is already running.",
    E_ANALYSIS_NOT_FOUND: "This report has not been analysed yet.",
}

router = APIRouter(prefix="/api/analysis", tags=["analysis"])
_setup_lock = threading.Lock()


AWAITING_OUTLINE = "The report has not been written yet: its outline is waiting for approval."
NO_REPORT = "This research run has no report to analyse."


def error(status: int, code: str, message: str | None = None) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message or MESSAGES[code]})


def store_of(app: Any) -> AnalysisStore:
    """The app's one analysis store (created on first use)."""
    with _setup_lock:
        store = getattr(app.state, "analysis_store", None)
        if store is None:
            store = app.state.analysis_store = AnalysisStore()
        return store


def get_store(request: Request) -> AnalysisStore:
    return store_of(request.app)


def forget_analysis(app: Any, report_id: str) -> None:
    """Delete the report's analysis: it summarises the report's text, so it goes with the report. Called when a report
    is deleted (the report registry's delete listener, set up in app/api/main.py) and when a research run is deleted
    with its account (its report may never have reached the registry). An analysis still running for it is not saved.
    Never raises: a failure is logged and the deletion of the report goes on."""
    try:
        jobs = getattr(app.state, "analysis_jobs", None)
        if jobs is not None:
            jobs.forget(report_id)
        store_of(app).delete(report_id)
    except InvalidReportId:
        pass  # no analysis can be saved under such an id
    except Exception:
        logger.exception("Deleting the analysis of report %s failed", report_id)


def get_jobs(request: Request, store: AnalysisStore = Depends(get_store)) -> AnalysisJobs:
    with _setup_lock:
        jobs = getattr(request.app.state, "analysis_jobs", None)
        if jobs is None:
            jobs = request.app.state.analysis_jobs = AnalysisJobs(store)
        return jobs


def current_report(request: Request, report_id: str, runner: ResearchRunner) -> tuple[Report, int | None]:
    """The report as it is now, and its version (see the module docstring)."""
    if not SAFE_ID.fullmatch(report_id):
        raise error(404, E_REPORT_NOT_FOUND)
    data = None
    status: str | None = None
    try:
        status = runner.status(report_id)["status"]
    except ResearchError as exc:
        if exc.code != E_RUN_NOT_FOUND:
            raise
    else:
        if status in WORKING:
            raise error(409, E_REPORT_NOT_READY)
        data = runner.report(report_id)
    if data:
        try:
            report = parse_report(data)
        except ReportValidationError:
            raise error(409, E_REPORT_INVALID) from None
        version = data.get("version")
        return report, version if isinstance(version, int) and not isinstance(version, bool) else None
    registry = getattr(request.app.state, "report_registry", None)
    if registry is not None and registry.exists(report_id):
        return registry.get(report_id), None
    if status is not None:  # the run exists but has no report (yet): never "does not exist" (PR #30 review)
        waiting = status == "awaiting_outline"
        raise error(409, E_REPORT_NOT_READY, AWAITING_OUTLINE if waiting else NO_REPORT)
    raise error(404, E_REPORT_NOT_FOUND)


@router.post("/{report_id}", status_code=202)
def start(
    report_id: str,
    request: Request,
    runner: ResearchRunner = Depends(get_runner),
    jobs: AnalysisJobs = Depends(get_jobs),
) -> dict[str, str]:
    report, version = current_report(request, report_id, runner)
    if not jobs.start(report, version):
        raise error(409, E_ANALYSIS_RUNNING)
    return {"status": "running"}


@router.get("/{report_id}")
def get(
    report_id: str,
    request: Request,
    runner: ResearchRunner = Depends(get_runner),
    jobs: AnalysisJobs = Depends(get_jobs),
) -> dict[str, Any]:
    try:
        report, _ = current_report(request, report_id, runner)
        current_hash: str | None = report_hash(report)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise
        current_hash = None  # being written or unreadable now: any saved analysis counts as out of date
    saved = jobs.store.load(report_id)
    job = jobs.state(report_id)
    if job is None and saved is None:
        raise error(404, E_ANALYSIS_NOT_FOUND)
    status = job.status if job is not None else "done"
    return {
        "status": status,
        "analysis": saved.model_dump() if saved is not None else None,
        "stale": saved is not None and saved.report_hash != current_hash,
        "message": job.message if job is not None and job.message else None,
    }
