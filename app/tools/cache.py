"""RA4: a small JSON disk cache for search results and fetched pages.

    cache = DiskCache(config.cache_dir / "pages", ttl_hours=24, mode="readwrite")
    cache.put(key, value)          # value must be JSON-serialisable
    cache.get(key)                 # the value, or None (missing, expired, corrupt, or mode "off")

Modes: readwrite (default), readonly (never writes, entries never expire), frozen (readonly, and the reader and the
search treat a missing entry as a miss instead of going to the web: the v1/v2 evaluation, so both versions see exactly
the same pages and searches; `cache.frozen`), off. Files are named by the sha256 of the key and written atomically
(a temporary file in the same folder, then os.replace), so a reader never sees half a file. A corrupt file is
ignored, never raised.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from app.agents.research.config import CacheMode

logger = logging.getLogger(__name__)


class DiskCache:
    def __init__(self, directory: Path, ttl_hours: float = 24, mode: CacheMode = "readwrite", now=time.time) -> None:
        self.directory = Path(directory)
        self.ttl_seconds = ttl_hours * 3600
        self.mode = mode
        self._now = now

    @property
    def frozen(self) -> bool:
        """True in mode "frozen": a missing entry must be treated as a miss, never fetched or searched live."""
        return self.mode == "frozen"

    def path(self, key: str) -> Path:
        return self.directory / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()}.json"

    def get(self, key: str) -> Any | None:
        if self.mode == "off":
            return None
        try:
            entry = json.loads(self.path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or entry.get("key") != key or "value" not in entry:
            return None
        stored_at = entry.get("stored_at")
        if self.mode == "readwrite" and self.ttl_seconds > 0:
            if not isinstance(stored_at, int | float) or self._now() - stored_at > self.ttl_seconds:
                return None
        return entry["value"]

    def put(self, key: str, value: Any) -> None:
        if self.mode != "readwrite":
            return
        path = self.path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            body = json.dumps({"key": key, "stored_at": self._now(), "value": value}, ensure_ascii=False)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(body)
                os.replace(tmp, path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except (OSError, TypeError, ValueError) as exc:
            logger.warning("Could not cache %s: %s", key[:80], type(exc).__name__)
