"""E3: the text of a cited page, for judging, read the way the research agent read it.

    pages = PageTexts()                    # real runs
    text, origin = pages.text(url)         # origin: "eval cache" | "app cache" | "fetched" | None (no text)

Order: the evaluation's research cache (pages read by the frozen and evaluated runs), then the app's research cache
(data/research_cache, opened READ ONLY), then a fresh fetch through the app's own reader (its safety checks included),
saved in eval/cache/pages so it is fetched once. Tests pass `fetch=None` and their own caches: no network.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from app.agents.research.config import ResearchConfig
from app.tools.cache import DiskCache
from app.tools.reader import READER_VERSION, canonical_url
from eval.config import CACHE_DIR, RESEARCH_CACHE

FOREVER = 24 * 365 * 10

__all__ = ["PageTexts", "live_fetch", "page_key"]


def page_key(url: str) -> str:
    """The research agent's own page cache key (app/tools/reader.fetch_page)."""
    return f"page|v{READER_VERSION}|{canonical_url(url)}"


def _readonly(directory: Path) -> DiskCache:
    return DiskCache(directory, ttl_hours=FOREVER, mode="readonly")


def _live_fetch(url: str) -> str | None:
    from app.tools.reader import fetch_page

    config = ResearchConfig.from_env()
    result = fetch_page(url, config, cache=DiskCache(CACHE_DIR / "pages", ttl_hours=FOREVER, mode="readwrite"))
    return result.text if result.status == "ok" and result.text else None


live_fetch = _live_fetch  # the evaluation runner passes it only with --live-pages (never in a v1/v2 comparison)


class PageTexts:
    def __init__(
        self,
        caches: list[tuple[str, DiskCache]] | None = None,
        fetch: Callable[[str], str | None] | None = _live_fetch,
    ) -> None:
        if caches is None:
            app_cache = ResearchConfig.from_env().cache_dir
            caches = [
                ("eval cache", _readonly(RESEARCH_CACHE / "pages")),
                ("app cache", _readonly(app_cache / "pages")),
            ]
        self.caches = caches
        self.fetch = fetch
        self._seen: dict[str, tuple[str | None, str | None]] = {}

    def text(self, url: str) -> tuple[str | None, str | None]:
        if url in self._seen:
            return self._seen[url]
        found: tuple[str | None, str | None] = (None, None)
        key = page_key(url)
        for origin, cache in self.caches:
            saved = cache.get(key)
            if isinstance(saved, dict) and saved.get("status") == "ok" and saved.get("text"):
                found = (str(saved["text"]), origin)
                break
        if found[0] is None and self.fetch is not None and url.lower().startswith(("http://", "https://")):
            try:
                text = self.fetch(url)
            except Exception:  # an unreachable page is "no page", never a crash
                text = None
            if text:
                found = (text, "fetched")
        self._seen[url] = found
        return found
