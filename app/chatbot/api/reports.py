"""JSON API for research reports: /api/reports (RAGBOT_TASKS.md T11, first part).

    PUT    /api/reports/{report_id}   save (or replace) a whole report; the body is the exported report JSON
    PUT    /api/reports/{report_id}/sections/{section_id}
                                      replace or add ONE section ({"section": {...}, "sources": [...full list...]});
                                      only that section is re-embedded. Safe only when citation numbers elsewhere did
                                      change; after a change that renumbers citations, save the whole report instead.
    GET    /api/reports               every saved report with its status
    GET    /api/reports/{report_id}   one report's status
    DELETE /api/reports/{report_id}   remove its chunks and its saved copy (also fine if it does not exist)

Errors always look like {"detail": {"code": "E_...", "message": "<plain English>"}}. An optional API key and rate limit
protect these routes (app/chatbot/security.py).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.access import REPORT, Viewer, record, visible
from app.chatbot.deps import Components, get_components, get_registry
from app.chatbot.kb.ingest import delete_report, ingest_report, replace_section
from app.chatbot.kb.registry import ReportNotFoundError, ReportRegistry
from app.chatbot.kb.schema import ReportValidationError, parse_report
from app.chatbot.models import utc_now
from app.chatbot.security import rate_limit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/reports", tags=["reports"])

MAX_SECTIONS = 30
MAX_SOURCES = 200
MAX_SECTION_CHARS = 60_000
MAX_REPORT_CHARS = 400_000


class ReportStatus(BaseModel):
    report_id: str
    title: str
    section_count: int
    chunk_count: int
    ingested_at: str | None
    updated_at: str


def _error(code: int, name: str, message: str) -> HTTPException:
    return HTTPException(code, {"code": name, "message": message})


def _too_big(data: dict[str, Any]) -> str | None:
    sections = data.get("sections") or []
    sources = data.get("sources") or []
    if not isinstance(sections, list) or not isinstance(sources, list):
        return None  # wrong types are reported by the contract checks
    if len(sections) > MAX_SECTIONS:
        return f"A report can have at most {MAX_SECTIONS} sections."
    if len(sources) > MAX_SOURCES:
        return f"A report can have at most {MAX_SOURCES} sources."
    texts = [str(s.get("text", "")) if isinstance(s, dict) else "" for s in sections]
    if any(len(t) > MAX_SECTION_CHARS for t in texts) or sum(map(len, texts)) > MAX_REPORT_CHARS:
        return "This report is too long to save."
    return None


def _status(registry: ReportRegistry, report_id: str) -> ReportStatus:
    record = registry.record(report_id)
    return ReportStatus(
        report_id=record.report.report_id,
        title=record.report.title,
        section_count=len(record.report.sections),
        chunk_count=record.chunk_count,
        ingested_at=record.ingested_at,
        updated_at=record.report.updated_at,
    )


@router.put("/{report_id}", response_model=ReportStatus, dependencies=[Depends(rate_limit)])
def save_report(
    report_id: str,
    body: dict[str, Any],
    response: Response,
    request: Request,
    user: Viewer,
    components: Components = Depends(get_components),
    registry: ReportRegistry = Depends(get_registry),
) -> ReportStatus:
    """Save the whole report (replacing any earlier copy). 201 when new, 200 when replaced."""
    if body.get("report_id") != report_id:
        message = "The report id in the address and in the body differ."
        raise _error(status.HTTP_400_BAD_REQUEST, "E_INVALID_INPUT", message)
    if (big := _too_big(body)) is not None:
        raise _error(413, "E_INVALID_INPUT", big)
    try:
        report = parse_report(body)
    except ReportValidationError as exc:
        raise _error(422, "E_INVALID_INPUT", "; ".join(exc.problems[:5])) from None
    if not components.can_index or components.embedder is None or components.store is None:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "E_STORE", "The knowledge base is not available right now.")
    existed = registry.exists(report_id)
    try:
        ingest_report(report, embedder=components.embedder, store=components.store, registry=registry)
    except Exception:
        logger.exception("Saving report %s failed", report_id)
        message = "The report could not be saved. Please try again."
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "E_STORE", message) from None
    response.status_code = status.HTTP_200_OK if existed else status.HTTP_201_CREATED
    record(request, REPORT, report_id, user)  # G7: a new report belongs to whoever saved it (no-op when off)
    return _status(registry, report_id)


class SectionUpdate(BaseModel):
    section: dict[str, Any]
    sources: list[dict[str, Any]]


@router.put(
    "/{report_id}/sections/{section_id}", response_model=ReportStatus, dependencies=[Depends(rate_limit)]
)
def replace_report_section(
    report_id: str,
    section_id: str,
    body: SectionUpdate,
    components: Components = Depends(get_components),
    registry: ReportRegistry = Depends(get_registry),
) -> ReportStatus:
    """Replace one section (or add it, if the id is new) and re-embed only that section."""
    try:
        data = registry.get(report_id).model_dump()
    except ReportNotFoundError:
        raise _error(status.HTTP_404_NOT_FOUND, "E_REPORT_NOT_FOUND", "That report does not exist.") from None
    if body.section.get("section_id") != section_id:
        message = "The section id in the address and in the body differ."
        raise _error(status.HTTP_400_BAD_REQUEST, "E_INVALID_INPUT", message)
    sections = [s for s in data["sections"] if s["section_id"] != section_id]
    position = next((i for i, s in enumerate(data["sections"]) if s["section_id"] == section_id), len(sections))
    sections.insert(position, body.section)
    data.update(sections=sections, sources=body.sources, updated_at=utc_now())
    if (big := _too_big(data)) is not None:
        raise _error(413, "E_INVALID_INPUT", big)
    try:
        report = parse_report(data)  # checked BEFORE anything changes: a bad section leaves the saved report as it was
    except ReportValidationError as exc:
        raise _error(422, "E_INVALID_INPUT", "; ".join(exc.problems[:5])) from None
    if not components.can_index or components.embedder is None or components.store is None:
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "E_STORE", "The knowledge base is not available right now.")
    try:
        replace_section(
            report, section_id, embedder=components.embedder, store=components.store, registry=registry
        )
    except Exception:
        logger.exception("Replacing section %s of report %s failed", section_id, report_id)
        message = "The section could not be saved. Please try again."
        raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "E_STORE", message) from None
    return _status(registry, report_id)


@router.get("", response_model=list[ReportStatus])
def list_reports(
    request: Request, user: Viewer, registry: ReportRegistry = Depends(get_registry)
) -> list[ReportStatus]:
    summaries = visible(request, REPORT, registry.list(), "report_id", user)  # G7: only your own (all when off)
    return [ReportStatus(**summary.model_dump()) for summary in summaries]


@router.get("/{report_id}", response_model=ReportStatus)
def get_report(report_id: str, registry: ReportRegistry = Depends(get_registry)) -> ReportStatus:
    try:
        return _status(registry, report_id)
    except ReportNotFoundError:
        raise _error(status.HTTP_404_NOT_FOUND, "E_REPORT_NOT_FOUND", "That report does not exist.") from None
    except ReportValidationError:
        raise _error(status.HTTP_500_INTERNAL_SERVER_ERROR, "E_INTERNAL", "That report could not be read.") from None


@router.delete("/{report_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_report(
    report_id: str,
    components: Components = Depends(get_components),
    registry: ReportRegistry = Depends(get_registry),
) -> Response:
    if components.store is not None:
        try:
            delete_report(report_id, store=components.store, registry=registry)
        except Exception:
            logger.exception("Deleting report %s failed", report_id)
            message = "The report could not be deleted. Please try again."
            raise _error(status.HTTP_503_SERVICE_UNAVAILABLE, "E_STORE", message) from None
    elif registry.exists(report_id):
        registry.delete(report_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
