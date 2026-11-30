"""D7 (A6): saved analyses, one JSON file per report under data/analysis/ (ANALYSIS_DIR to move it).

    store = AnalysisStore()                   # default folder
    store.save(analysis)                      # atomic: a temporary file in the same folder, then os.replace
    store.load(report_id)                     # the Analysis, or None (none saved, or an unreadable file)
    store.delete(report_id)

A report id must match SAFE_ID (letters, digits, "_" and "-") before it becomes a file name, so no id can point
outside the folder ("../x", "a/b", absolute paths); a bad id raises InvalidReportId.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path

from pydantic import ValidationError

from app.agents.analysis.schema import Analysis
from app.config import ROOT_DIR

logger = logging.getLogger(__name__)

SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

__all__ = ["SAFE_ID", "AnalysisStore", "InvalidReportId", "default_directory"]


class InvalidReportId(ValueError):
    """A report id that cannot be used as a file name."""


def default_directory() -> Path:
    configured = os.environ.get("ANALYSIS_DIR", "").strip()
    return Path(configured) if configured else ROOT_DIR / "data" / "analysis"


class AnalysisStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory is not None else default_directory()

    def path(self, report_id: str) -> Path:
        if not isinstance(report_id, str) or not SAFE_ID.fullmatch(report_id):
            raise InvalidReportId("not a valid report id")
        return self.directory / f"{report_id}.json"

    def load(self, report_id: str) -> Analysis | None:
        path = self.path(report_id)
        try:
            return Analysis.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValidationError, ValueError):
            logger.warning("Saved analysis of %s cannot be read; it is ignored", report_id)
            return None

    def save(self, analysis: Analysis) -> None:
        path = self.path(analysis.report_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=".analysis-", suffix=".tmp", dir=self.directory)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(analysis.model_dump_json(indent=2))
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def delete(self, report_id: str) -> bool:
        try:
            self.path(report_id).unlink()
            return True
        except FileNotFoundError:
            return False
