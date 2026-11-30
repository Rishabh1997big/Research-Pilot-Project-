"""Real web searches. Skipped by default; run with:  uv run pytest -m live"""

import pytest

from app.config import settings
from app.tools.search import TavilySearch, canonical_url, default_search_provider, search_many

pytestmark = pytest.mark.live


def test_real_search_returns_unique_allowed_urls(config):
    hits = search_many(
        default_search_provider(), ["electric two-wheeler sales India", "electric scooter market share India"], config
    )

    assert hits, "no results"
    assert all(h.url.startswith("http") for h in hits)
    assert len({canonical_url(h.url) for h in hits}) == len(hits)


def test_tavily_alone():
    if not settings.tavily_api_key.strip():
        pytest.skip("TAVILY_API_KEY is empty in .env")

    hits = TavilySearch(settings.tavily_api_key.strip()).search("electric scooter subsidy India", 5)

    assert hits and hits[0].rank == 1
