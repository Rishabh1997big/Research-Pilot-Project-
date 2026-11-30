"""D7 (A6): where analyses are kept: one JSON file per report under ANALYSIS_DIR (default data/analysis/).

Same style as the report registry (app/chatbot/kb/registry.py): atomic writes (a crash never leaves half a file), one
lock, and report ids checked against the report id pattern, so a crafted id can never reach a path outside the folder.

Windows: a file open for reading cannot be replaced (and the other way round), both fail with PermissionError. So
there is ONE store (and lock) per folder in the process (default_store / store_for), reads and writes never overlap,
and a replace or read that still meets a busy file (another process, a virus scanner) is retried a few times.

    store = default_store()
    store.save(analysis)
    saved = store.load(report_id)            # None when there is none (or it is unreadable)
    stale = is_stale(saved, report)          # the report changed since the analysis

report_hash(): sha256 of every section's section_id + text, in section order (by index). The same function works on
a Report (the registry's) and on report JSON (the research runner's, used by the download).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, TypeVar

from pydantic import ValidationError

from app.agents.analysis.schema import Analysis
from app.chatbot.kb.schema import ID_PATTERN, Report

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DIR = PROJECT_ROOT / "data" / "analysis"

T = TypeVar("T")
BUSY_RETRIES = 5
BUSY_WAIT_SECONDS = 0.05

__all__ = ["AnalysisStore", "default_store", "is_stale", "report_hash", "store_for"]


def report_hash(report_or_sections: Report | dict[str, Any] | Iterable[Any]) -> str:
    """sha256 of every section's section_id + text, sections in index order."""
    if isinstance(report_or_sections, Report):
        sections: Iterable[Any] = report_or_sections.sections
    elif isinstance(report_or_sections, dict):
        sections = report_or_sections.get("sections") or []
    else:
        sections = report_or_sections
    pairs = []
    for position, section in enumerate(sections):
        get = section.get if isinstance(section, dict) else lambda key, s=section: getattr(s, key, None)
        index = get("index")
        pairs.append((int(index) if isinstance(index, int) else position, str(get("section_id")), str(get("text"))))
    digest = hashlib.sha256()
    for _, section_id, text in sorted(pairs, key=lambda pair: pair[0]):
        digest.update(section_id.encode("utf-8"))
        digest.update(text.encode("utf-8"))
    return digest.hexdigest()


def is_stale(analysis: Analysis, report: Report | dict[str, Any]) -> bool:
    return analysis.report_hash != report_hash(report)


class AnalysisStore:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def path(self, report_id: str) -> Path:
        if not isinstance(report_id, str) or not ID_PATTERN.match(report_id):
            raise ValueError("not a valid report id")
        return self.directory / f"{report_id}.json"

    def save(self, analysis: Analysis) -> None:
        path = self.path(analysis.report_id)
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=f"{analysis.report_id}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(analysis.model_dump(), fh, indent=2, ensure_ascii=False)
                _when_free(lambda: os.replace(tmp, path))  # atomic: readers never see a half-written file
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise

    def load(self, report_id: str) -> Analysis | None:
        """The saved analysis, or None when there is none, the id is not valid, or the file is unreadable (logged)."""
        try:
            path = self.path(report_id)
        except ValueError:
            return None
        with self._lock:
            if not path.exists():
                return None
            try:
                return Analysis.model_validate_json(_when_free(lambda: path.read_text(encoding="utf-8")))
            except (OSError, ValueError, ValidationError) as exc:
                logger.warning("Analysis file %s is unreadable (%s); ignored", path.name, type(exc).__name__)
                return None

    def delete(self, report_id: str) -> bool:
        try:
            path = self.path(report_id)
        except ValueError:
            return False
        with self._lock:
            if not path.exists():
                return False
            _when_free(path.unlink)
            return True


_stores: dict[Path, AnalysisStore] = {}
_stores_lock = threading.Lock()


def store_for(directory: Path) -> AnalysisStore:
    """The one store for `directory` in this process, so every request and background run shares its lock."""
    key = Path(directory).resolve()
    with _stores_lock:
        if key not in _stores:
            _stores[key] = AnalysisStore(key)
        return _stores[key]


def default_store() -> AnalysisStore:
    """The shared store in ANALYSIS_DIR (tests point it at a temporary folder), else data/analysis/."""
    configured = os.environ.get("ANALYSIS_DIR", "").strip()
    return store_for(Path(configured) if configured else DEFAULT_DIR)


def _when_free(action: Callable[[], T]) -> T:
    """Run `action`, retrying a few times while Windows reports the file as in use (PermissionError)."""
    for attempt in range(1, BUSY_RETRIES + 1):
        try:
            return action()
        except PermissionError:
            if attempt == BUSY_RETRIES:
                raise
            time.sleep(BUSY_WAIT_SECONDS * attempt)
    raise AssertionError("unreachable")
