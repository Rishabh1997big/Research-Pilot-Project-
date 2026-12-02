"""Where reports are kept: one JSON file per report under REPORTS_DIR (default: <data_dir>/reports).

Same style as app/storage/json_store.py: atomic writes (a crash never leaves half a file), one lock for writers, and
ids checked against a strict pattern so a crafted id can never escape the folder.

Each file holds a ReportRecord: the report itself plus its knowledge-base status (when it was last ingested and how
many chunks that produced). Saving a report keeps the earlier status unless a new one is given.

Other parts of the app can ask to hear about deletions (on_delete): deleting a report, by itself or with its account,
then also removes what they keep about it (the analysis, D7). A listener that fails is logged and never blocks the
delete.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.chatbot.kb.schema import ID_PATTERN, Report, ReportValidationError, validate_report

logger = logging.getLogger(__name__)


class ReportNotFoundError(KeyError):
    """No report with this id is stored (or the id is not a valid report id)."""


class ReportRecord(BaseModel):
    report: Report
    ingested_at: str | None = None
    chunk_count: int = 0


class ReportSummary(BaseModel):
    report_id: str
    title: str
    section_count: int
    chunk_count: int
    ingested_at: str | None
    updated_at: str


class ReportRegistry:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._delete_listeners: list[Callable[[str], object]] = []

    def on_delete(self, listener: Callable[[str], object]) -> None:
        """Call `listener(report_id)` after every delete (also when the report file was already gone)."""
        self._delete_listeners.append(listener)

    def _path(self, report_id: str) -> Path:
        if not isinstance(report_id, str) or not ID_PATTERN.match(report_id):
            raise ReportNotFoundError(report_id)
        return self.directory / f"{report_id}.json"

    def _write(self, record: ReportRecord) -> None:
        path = self._path(record.report.report_id)
        fd, tmp = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record.model_dump(), fh, indent=2, ensure_ascii=False)
            os.replace(tmp, path)  # atomic: readers never see a half-written file
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _read(self, path: Path) -> ReportRecord:
        try:
            return ReportRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError) as exc:
            raise ReportValidationError([f"stored report {path.name} is unreadable: {type(exc).__name__}"]) from None

    def save(self, report: Report, *, ingested_at: str | None = None, chunk_count: int | None = None) -> ReportRecord:
        """Store `report` (validated first). The ingest status is kept from the earlier copy unless given here."""
        validate_report(report)
        with self._lock:
            path = self._path(report.report_id)
            previous = self._read(path) if path.exists() else None
            record = ReportRecord(
                report=report,
                ingested_at=ingested_at if ingested_at is not None else (previous.ingested_at if previous else None),
                chunk_count=chunk_count if chunk_count is not None else (previous.chunk_count if previous else 0),
            )
            self._write(record)
        return record

    def mark_ingested(self, report_id: str, *, chunk_count: int, ingested_at: str) -> ReportRecord:
        """Record that the knowledge base now holds `chunk_count` chunks for this report."""
        with self._lock:
            record = self.record(report_id)
            record = ReportRecord(report=record.report, ingested_at=ingested_at, chunk_count=chunk_count)
            self._write(record)
        return record

    def record(self, report_id: str) -> ReportRecord:
        path = self._path(report_id)
        if not path.exists():
            raise ReportNotFoundError(report_id)
        return self._read(path)

    def get(self, report_id: str) -> Report:
        return self.record(report_id).report

    def exists(self, report_id: str) -> bool:
        try:
            return self._path(report_id).exists()
        except ReportNotFoundError:
            return False

    def list(self) -> list[ReportSummary]:
        """Every readable stored report, newest first. Unreadable files are skipped (and logged), never fatal."""
        summaries = []
        for path in self.directory.glob("*.json"):
            try:
                record = self._read(path)
            except ReportValidationError:
                logger.warning("Skipping unreadable report file %s", path.name)
                continue
            summaries.append(
                ReportSummary(
                    report_id=record.report.report_id,
                    title=record.report.title,
                    section_count=len(record.report.sections),
                    chunk_count=record.chunk_count,
                    ingested_at=record.ingested_at,
                    updated_at=record.report.updated_at,
                )
            )
        return sorted(summaries, key=lambda s: s.updated_at, reverse=True)

    def delete(self, report_id: str) -> bool:
        """Remove the report. Returns False (no error) if it was not stored. Delete listeners run either way."""
        with self._lock:
            path = self._path(report_id)
            removed = path.exists()
            if removed:
                path.unlink()
        for listener in list(self._delete_listeners):
            try:
                listener(report_id)
            except Exception:
                logger.exception("A listener failed after deleting report %s", report_id)
        return removed
