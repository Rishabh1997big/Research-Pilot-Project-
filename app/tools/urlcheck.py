"""RA12: re-check that cited URLs still answer, before the report is shown.

    check_url(url, config, fetched_at=...)   # "ok" | "broken" | "blocked" | "timeout"

- A source read less than an hour ago is "ok" without any request (it was just fetched).
- Otherwise a HEAD request (a GET of one byte, Range: bytes=0-0, when HEAD is refused) through the SSRF guard,
  following up to 5 redirects with the guard on every hop, within verify_url_timeout_s.
- 2xx: ok. 404, 410, a host that does not resolve, or a redirect to an unsafe address: broken. 401, 402, 403, 429 and
  999 (and other 4xx): blocked. A timeout or a 5xx: timeout.
"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urljoin

import httpx

from app.agents.research.config import ResearchConfig
from app.tools.netsafe import Resolver, connected_to_public_address, is_public_url
from app.tools.reader import user_agent

UrlStatus = Literal["ok", "broken", "blocked", "timeout"]
MAX_REDIRECTS = 5
FRESH = timedelta(hours=1)
HEAD_REFUSED = {403, 405, 501}


def check_url(
    url: str,
    config: ResearchConfig,
    *,
    client: httpx.Client | None = None,
    resolver: Resolver | None = None,
    fetched_at: str | None = None,
    now: datetime | None = None,
) -> UrlStatus:
    if fetched_at and now is not None:
        try:
            if now - datetime.fromisoformat(fetched_at) < FRESH:
                return "ok"
        except ValueError:
            pass
    own_client = client is None
    client = client or httpx.Client(follow_redirects=False)
    try:
        code = _status(url, client, resolver, config.verify_url_timeout_s)
    except httpx.TimeoutException:
        return "timeout"
    except httpx.HTTPError:
        return "broken"
    finally:
        if own_client:
            client.close()
    if code is None or code in (404, 410):
        return "broken"
    if 200 <= code < 300:
        return "ok"
    if code >= 500:
        return "timeout"
    return "blocked"


def check_urls(
    urls: Iterable[tuple[str, str, str | None]],
    config: ResearchConfig,
    *,
    client: httpx.Client | None = None,
    resolver: Resolver | None = None,
    now: datetime | None = None,
) -> dict[str, UrlStatus]:
    """{key: status} for (key, url, fetched_at) triples, fetch_concurrency at a time."""
    items = list(urls)
    if not items:
        return {}

    def one(item: tuple[str, str, str | None]) -> tuple[str, UrlStatus]:
        key, url, fetched_at = item
        return key, check_url(url, config, client=client, resolver=resolver, fetched_at=fetched_at, now=now)

    with ThreadPoolExecutor(max_workers=min(config.fetch_concurrency, len(items))) as pool:
        return dict(pool.map(one, items))


def _status(url: str, client: httpx.Client, resolver: Resolver | None, timeout: float) -> int | None:
    """The final HTTP status, or None when the URL (or a redirect) is unsafe or does not resolve."""
    headers = {"User-Agent": user_agent()}
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        if not is_public_url(current, resolver)[0]:
            return None
        response = client.request("HEAD", current, headers=headers, timeout=timeout)
        if response.status_code in HEAD_REFUSED:
            # streamed and closed unread: a server that ignores Range must not make us download the whole page
            request = client.build_request("GET", current, headers={**headers, "Range": "bytes=0-0"}, timeout=timeout)
            response = client.send(request, stream=True)
            response.close()
        if not connected_to_public_address(response):
            return None
        if response.is_redirect and response.headers.get("location"):
            current = urljoin(current, response.headers["location"])
            continue
        return response.status_code
    return None
