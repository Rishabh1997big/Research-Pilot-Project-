"""RA15 (tracker T24): the research API (spec 3.7). Mounted in app/api/main.py under /api/research.

Every error is {"detail": {"code": "E_...", "message": "<plain English>"}}; no traceback, exception name, prompt or
key ever reaches a response. Status codes: invalid topic, outline or change 422; unknown run 404; wrong state or busy
409; limits 429; anything unexpected 500. No endpoint waits for research: the runner does the work in the
background and the client follows it with GET .../events (Server-Sent Events) or by polling GET .../{run_id}.

When the API_KEY environment variable is set, every call needs the header X-API-Key with that value (401 otherwise).
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import threading
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.agents.analysis.export import analysis_sections
from app.agents.analysis.graph import report_hash
from app.agents.analysis.store import AnalysisStore
from app.agents.research import errors
from app.agents.research.errors import ResearchError, public_message
from app.agents.research.events import TERMINAL_TYPES
from app.agents.research.runner import ResearchRunner
from app.api.access import REPORT, Viewer, guard, record, visible
from app.chatbot.kb.schema import parse_report
from app.export import FORMATS, export_report, filename_for
from app.export.common import Section

logger = logging.getLogger(__name__)

HEARTBEAT_S = 15.0
ENDED_STATUSES = {"completed", "completed_with_warnings", "failed", "cancelled", "refused", "needs_clarification"}
STATUS_BY_CODE = {
    errors.E_TOPIC_INVALID: 422,
    errors.E_TOPIC_VAGUE: 422,
    errors.E_TOPIC_UNSAFE: 422,
    errors.E_OUTLINE_INVALID: 422,
    errors.E_CHANGE_UNCLEAR: 422,
    errors.E_CHANGE_UNSUPPORTED: 422,
    errors.E_RUN_NOT_FOUND: 404,
    errors.E_RUN_NOT_AWAITING: 409,
    errors.E_RUN_BUSY: 409,
    errors.E_BUSY: 409,
    errors.E_LIMIT_REACHED: 429,
    errors.E_BUDGET_EXCEEDED: 429,
    errors.E_UNAUTHORIZED: 401,
    errors.E_KB_DELIVERY: 502,
}


# ---- request and response models (unknown fields are ignored) ----


class _Body(BaseModel):
    model_config = ConfigDict(extra="ignore")


class StartBody(_Body):
    topic: str
    options: dict[str, Any] = Field(default_factory=dict)


class OutlineBody(_Body):
    action: Literal["approve", "revise", "cancel"]
    outline: list[dict[str, Any]] | None = Field(default=None, max_length=50)
    note: str | None = Field(default=None, max_length=2000)


class ChangeBody(_Body):
    text: str = Field(max_length=5000)  # the change node asks for 1 to 1000 characters after trimming


class ConfirmBody(_Body):
    confirm: bool


class ClarifyBody(_Body):
    topic: str


class RunStatus(BaseModel):
    run_id: str
    status: str
    topic: str
    outline: list[dict[str, Any]] | None = None
    pending: dict[str, Any] | None = None
    progress: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    report_version: int | None = None
    sections_ready: list[dict[str, Any]] = Field(default_factory=list)  # written so far, with draft text (Step 2)


class RunSummary(BaseModel):
    run_id: str
    topic: str
    status: str
    created_at: str
    updated_at: str


# ---- dependencies ----

_runner: ResearchRunner | None = None
_runner_lock = threading.Lock()


def get_runner() -> ResearchRunner:
    """The process's runner, created on first use from the RA_* settings. Tests override this dependency."""
    global _runner
    with _runner_lock:
        if _runner is None:
            from app.agents.research.config import ResearchConfig

            _runner = ResearchRunner(ResearchConfig.from_env())
        return _runner


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    expected = os.environ.get("API_KEY", "").strip()
    if expected and not hmac.compare_digest((x_api_key or "").encode(), expected.encode()):
        raise api_error(errors.E_UNAUTHORIZED)


# guard (G7): with ACCOUNTS_REQUIRED on, a run id in the path must belong to the signed-in user; off: no check at all
router = APIRouter(prefix="/api/research", tags=["research"], dependencies=[Depends(require_api_key), Depends(guard)])


def api_error(code: str, message: str | None = None) -> HTTPException:
    return HTTPException(
        STATUS_BY_CODE.get(code, 500), detail={"code": code, "message": message or public_message(code)}
    )


def call(fn, *args, **kwargs):
    """Run a runner method; ResearchErrors become friendly HTTP errors."""
    try:
        return fn(*args, **kwargs)
    except ResearchError as exc:
        raise api_error(exc.code, exc.message) from None


# ---- endpoints (plain def: FastAPI runs them in its thread pool) ----


@router.post("", status_code=202)
def start(body: StartBody, request: Request, user: Viewer, runner: ResearchRunner = Depends(get_runner),
          idempotency_key: str | None = Header(default=None)) -> dict[str, str]:  # fmt: skip
    topic = " ".join(body.topic.split())
    if not 3 <= len(topic) <= 300:
        raise api_error(errors.E_TOPIC_INVALID)
    status = call(runner.start, topic, body.options, idempotency_key=idempotency_key)
    record(request, REPORT, status["run_id"], user)
    return {"run_id": status["run_id"], "status": status["status"]}


@router.get("")
def list_runs(request: Request, user: Viewer, runner: ResearchRunner = Depends(get_runner)) -> list[RunSummary]:
    return [RunSummary(**r) for r in visible(request, REPORT, runner.list(), "run_id", user)]


@router.get("/{run_id}")
def status(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    return RunStatus(**call(runner.status, run_id))


@router.post("/{run_id}/outline", status_code=202)
def outline(run_id: str, body: OutlineBody, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    if body.action == "cancel":
        return RunStatus(**call(runner.cancel, run_id))
    decision = body.model_dump(exclude_none=True)
    return RunStatus(**call(runner.submit_outline, run_id, decision))


@router.post("/{run_id}/changes", status_code=202)
def changes(run_id: str, body: ChangeBody, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    if not body.text.strip() or len(body.text) > 1000:
        raise api_error(errors.E_CHANGE_UNCLEAR, "Please describe the change in 1 to 1000 characters.")
    return RunStatus(**call(runner.submit_change, run_id, body.text))


@router.post("/{run_id}/changes/confirm", status_code=202)
def confirm(run_id: str, body: ConfirmBody, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    return RunStatus(**call(runner.confirm_change, run_id, body.confirm))


@router.post("/{run_id}/clarify", status_code=202)
def clarify(run_id: str, body: ClarifyBody, runner: ResearchRunner = Depends(get_runner)) -> dict[str, str]:
    status = call(runner.clarify, run_id, body.topic)
    return {"run_id": status["run_id"], "status": status["status"]}


@router.post("/{run_id}/cancel", status_code=202)
def cancel(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    return RunStatus(**call(runner.cancel, run_id))


@router.post("/{run_id}/resume", status_code=202)
def resume(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> RunStatus:
    return RunStatus(**call(runner.resume, run_id))


@router.get("/{run_id}/report")
def report(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> dict[str, Any]:
    result = call(runner.report, run_id)
    if result is None:
        raise HTTPException(409, detail={"code": errors.E_RUN_NOT_AWAITING, "message": "The report is not ready yet."})
    return result


@router.get("/{run_id}/report/download")
def download(
    run_id: str,
    request: Request,
    fmt: str = Query(default="pdf", alias="format"),
    runner: ResearchRunner = Depends(get_runner),
) -> Response:
    """H1 to H5: the report as a file (pdf, docx or md), with its analysis when an up-to-date one is saved. Like every
    route here it is owner-only when accounts are on."""
    fmt = fmt.strip().lower()
    if fmt not in FORMATS:
        message = "Choose a download format: pdf, docx or md."
        raise HTTPException(422, detail={"code": "E_INVALID_INPUT", "message": message})
    result = report(run_id, runner)
    analysis = _analysis_for_download(request, run_id, result)
    try:
        body = export_report(result, fmt, analysis=analysis) if analysis else export_report(result, fmt)
    except Exception:
        logger.exception("Could not make the %s download of run %s", fmt, run_id)
        message = "The file could not be made. Please try another format."
        raise HTTPException(500, detail={"code": "E_EXPORT_FAILED", "message": message}) from None
    headers = {
        "Content-Disposition": f'attachment; filename="{filename_for(result, fmt)}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=body, media_type=FORMATS[fmt], headers=headers)


def _analysis_for_download(request: Request, run_id: str, result: dict[str, Any]) -> list[Section]:
    """H5: the saved analysis as extra sections, only when it matches the report as it is now (not stale). Anything
    going wrong here only leaves the analysis out: the download itself never fails because of it."""
    try:
        store = getattr(request.app.state, "analysis_store", None) or AnalysisStore()
        saved = store.load(run_id)
        if saved is None:
            return []
        current = parse_report(result)
        if saved.report_hash != report_hash(current):
            return []
        return analysis_sections(saved, current)
    except Exception:
        logger.warning("The analysis of run %s was left out of its download", run_id, exc_info=True)
        return []


@router.get("/{run_id}/report/versions")
def versions(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> list[dict[str, Any]]:
    return call(runner.versions, run_id)


@router.post("/{run_id}/kb", status_code=202)
def deliver(run_id: str, runner: ResearchRunner = Depends(get_runner)) -> dict[str, Any]:
    return call(runner.deliver, run_id)


@router.get("/{run_id}/events")
def stream_events(
    run_id: str,
    runner: ResearchRunner = Depends(get_runner),
    last_event_id: str | None = Header(default=None),
) -> StreamingResponse:
    call(runner.status, run_id)  # 404 before the stream starts
    # ASCII digits only: "²".isdigit() is True but int("²") raises (a 500 before this fix)
    after = int(last_event_id) if last_event_id and re.fullmatch(r"[0-9]{1,18}", last_event_id) else 0
    return StreamingResponse(sse(runner, run_id, after), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})  # fmt: skip


def sse(runner: ResearchRunner, run_id: str, after_seq: int, heartbeat_s: float = HEARTBEAT_S) -> Iterator[str]:
    """Stored events after `after_seq`, then new ones; a keep-alive comment every heartbeat_s seconds; the stream ends
    after a terminal event (done, cancelled) once the run is idle, so no thread waits forever."""
    last = after_seq
    quiet = 0.0
    while True:
        batch = runner.store.events_after(run_id, last)
        for event in batch:
            last = event.seq
            yield f"id: {event.seq}\nevent: {event.type}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"
        if not runner.is_busy(run_id):
            ended = batch and batch[-1].type in TERMINAL_TYPES
            if ended or runner.store.get(run_id)["status"] in ENDED_STATUSES:
                return
        if batch:
            quiet = 0.0
            continue
        runner.store.wait(1.0)
        quiet += 1.0
        if quiet >= heartbeat_s:
            quiet = 0.0
            yield ": keep-alive\n\n"
