"""RA4 (tracker T08): fetch pages safely and politely and return their clean text as a PageResult.

    from app.tools.reader import HttpFetcher, fetch_page

    fetcher = HttpFetcher(config)                      # one per run: shared rate limits and robots cache
    page = fetch_page(url, config, fetcher=fetcher, cache=cache, budget=budget, counters=metrics)
    page.status        # "ok", or why the page cannot be used (blocked, paywall, timeout, robots, unsafe_url...)

fetch() never raises: every failure is a status (spec 3.5). How a page is read:
1. SSRF guard (app.tools.netsafe) before the first request and after every redirect; at most 5 redirects.
2. robots.txt is obeyed (respect_robots), cached per host for an hour; a missing robots file means allowed.
3. Politeness: one request at a time per site with domain_delay_s between them, fetch_concurrency in total, and an
   honest User-Agent naming the project (and READER_CONTACT when set; Wikipedia blocks readers without a contact).
   A 401/402/403/429/999 answer means "blocked": the page is skipped, never worked around.
4. The body is streamed and cut off at page_max_bytes (too_large). Only HTML, XHTML, plain text and PDF are read.
5. Extraction: trafilatura for HTML (main text, tables kept, comments dropped), pypdf for the first
   page_max_pdf_pages pages of a PDF (lines joined into paragraphs, see tidy_pdf_text), plain text as it is.
   Paragraphs are separated by a blank line.
6. Quality gates: under 400 characters is "empty"; a short text asking to subscribe or sign in is "paywall"; a bot
   check is "blocked"; text with almost no English stop words is "unsupported_language".

fetch_page() adds the disk cache (keyed by canonical URL; usable pages and permanent failures are cached, temporary
ones such as timeouts, 429 and 5xx are not) and counts real fetches against max_total_fetches.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import threading
import unicodedata
import warnings
import zlib
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from pypdf import PdfReader

from app.agents.research.budgets import SYSTEM_CLOCK, Clock, RunBudget
from app.agents.research.config import ResearchConfig
from app.agents.research.schemas import PageResult
from app.config import settings
from app.tools.cache import DiskCache
from app.tools.netsafe import HOST_NOT_FOUND, Resolver, connected_to_public_address, is_public_url
from app.tools.search import canonical_url, domain_of

warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
import trafilatura  # noqa: E402

logging.getLogger("pypdf").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)

READER_VERSION = 3  # part of the cache key: raise it when the reader learns to read pages it used to skip
MAX_REDIRECTS = 5
ROBOTS_TTL_S = 3600
MIN_TEXT_CHARS = 400
PAYWALL_MAX_CHARS = 1500
PAYWALL_PHRASES = (
    "subscribe to continue",
    "sign in to read",
    "create a free account to continue",
    "already a subscriber",
)
BLOCK_PHRASES = ("verify you are human", "enable javascript and cookies", "access denied", "captcha")
BOT_CHECK_MAX_CHARS = 2000
BLOCKED_STATUS = {401, 402, 403, 429, 999}
TEMPORARY_HTTP = {408, 425, 429}  # plus every 5xx: not cached, tried again next time
HTML_TYPES = ("text/html", "application/xhtml+xml")
ACCEPTED_TYPES = (*HTML_TYPES, "text/plain", "application/pdf")
FILE_NAME_TITLE = re.compile(r"(\.(docx?|pdf|pptx?|xlsx?)\s*$)|(^microsoft (word|powerpoint) -)", re.IGNORECASE)
LINE_END_HYPHEN = re.compile(r"(\w+)-\n(\w+)")
WORDS = re.compile(r"[a-zà-ÿ]+", re.IGNORECASE)
STOPWORDS = frozenset(
    "the of and to in a is that for it as was with be by on not he i this are or his from at which but have an "
    "they you were her she there been one all we their has would when if so what can more will no out up into do "
    "its about than them some could these other our also".split()
)
MIN_STOPWORD_SHARE = 0.05
MIN_WORDS_FOR_LANGUAGE = 50
PERMANENT_STATUSES = {"ok", "unsupported_type", "too_large", "empty", "paywall", "unsupported_language", "robots"}


def user_agent() -> str:
    contact = settings.reader_contact.strip()
    return f"ResearchPilot/0.1 (student project; +{contact})" if contact else "ResearchPilot/0.1 (student project)"


class HttpFetcher:
    """PageFetcher over httpx (spec 3.5). Share one instance per run."""

    def __init__(
        self,
        config: ResearchConfig,
        client: httpx.Client | None = None,
        resolver: Resolver | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self.client = client or httpx.Client(follow_redirects=False)
        self.resolver = resolver
        self.clock = clock or SYSTEM_CLOCK
        self.user_agent = user_agent()
        self._slots = threading.BoundedSemaphore(config.fetch_concurrency)
        self._domain_locks: dict[str, threading.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._locks_lock = threading.Lock()
        self._robots: dict[str, tuple[float, RobotFileParser | None]] = {}

    # ---- PageFetcher ----

    def fetch(self, url: str) -> PageResult:
        try:
            with self._slots:
                return self._fetch(url)
        except Exception as exc:  # fetch() never raises
            logger.warning("Unexpected reader error on %s: %s", url[:200], type(exc).__name__)
            return _failure(url, url, "error", reason="unexpected error")

    # ---- internals ----

    def _fetch(self, url: str) -> PageResult:
        deadline = self.clock.monotonic() + self.config.page_timeout_s
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            safe, reason = is_public_url(current, self.resolver)
            if not safe:
                status = "http_error" if reason == HOST_NOT_FOUND else "unsafe_url"
                return _failure(url, current, status, reason=reason)  # type: ignore[arg-type]
            if self.config.respect_robots and not self._robots_allow(current):
                return _failure(url, current, "robots", reason="disallowed by robots.txt")
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                return _failure(url, current, "timeout", reason="timed out")
            try:
                with self._polite(domain_of(current)):
                    request = self.client.build_request(
                        "GET", current, headers=self._headers(), timeout=httpx.Timeout(remaining)
                    )
                    response = self.client.send(request, stream=True)
            except httpx.TimeoutException:
                return _failure(url, current, "timeout", reason="timed out")
            except httpx.HTTPError as exc:
                return _failure(url, current, "error", reason=type(exc).__name__)
            try:
                if not connected_to_public_address(response):
                    return _failure(url, current, "unsafe_url", reason="connected to a private address")
                if response.is_redirect and response.headers.get("location"):
                    current = urljoin(current, response.headers["location"])
                    continue
                return self._read_response(url, current, response, deadline)
            finally:
                response.close()
        return _failure(url, current, "error", reason="too many redirects")

    def _read_response(self, url: str, current: str, response: httpx.Response, deadline: float) -> PageResult:
        code = response.status_code
        if code in BLOCKED_STATUS:
            return _failure(url, current, "blocked", http_status=code, reason=f"HTTP {code}")
        if not 200 <= code < 300:
            return _failure(url, current, "http_error", http_status=code, reason=f"HTTP {code}")
        kind = _content_kind(response.headers.get("content-type", ""), current)
        if kind is None:
            content_type = response.headers.get("content-type", "") or "no content type"
            return _failure(url, current, "unsupported_type", http_status=code, reason=content_type[:80])
        try:
            body = read_limited(response, self.config.page_max_bytes, deadline, self.clock)
        except BodyTooLarge:
            return _failure(url, current, "too_large", http_status=code, reason="page too large")
        except (httpx.TimeoutException, BodyTimeout):
            return _failure(url, current, "timeout", http_status=code, reason="timed out")
        except UnsupportedEncoding as exc:
            return _failure(url, current, "unsupported_type", http_status=code, reason=str(exc)[:80])
        return extract(url, current, body, kind, self.config, http_status=code)

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,text/plain;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            # only encodings read_limited() can decompress with an output limit (no brotli or zstd bombs)
            "Accept-Encoding": "gzip, deflate",
        }

    @contextmanager
    def _polite(self, domain: str) -> Iterator[None]:
        """One request at a time per site, at least domain_delay_s after the previous one."""
        with self._locks_lock:
            lock = self._domain_locks.setdefault(domain, threading.Lock())
        with lock:
            last = self._last_request.get(domain)
            if last is not None:
                wait = last + self.config.domain_delay_s - self.clock.monotonic()
                if wait > 0:
                    self.clock.sleep(wait)
            try:
                yield
            finally:
                self._last_request[domain] = self.clock.monotonic()

    def _robots_allow(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme.lower()}://{(parts.netloc or '').lower()}"
        now = self.clock.monotonic()
        cached = self._robots.get(origin)
        if cached is None or now - cached[0] > ROBOTS_TTL_S:
            cached = (now, self._load_robots(origin))
            self._robots[origin] = cached
        parser = cached[1]
        return True if parser is None else parser.can_fetch(self.user_agent, url)

    def _load_robots(self, origin: str) -> RobotFileParser | None:
        """The parsed robots.txt, or None (allowed) when it is missing or cannot be read."""
        deadline = self.clock.monotonic() + self.config.page_timeout_s
        try:
            with self._polite(domain_of(origin)):
                request = self.client.build_request(
                    "GET", f"{origin}/robots.txt", headers=self._headers(),
                    timeout=httpx.Timeout(self.config.page_timeout_s),
                )  # fmt: skip
                response = self.client.send(request, stream=True)
            try:
                if response.status_code != 200:
                    return None
                body = read_limited(response, ROBOTS_MAX_BYTES, deadline, self.clock)
            finally:
                response.close()
        except (httpx.HTTPError, BodyTooLarge, BodyTimeout, UnsupportedEncoding):
            return None
        parser = RobotFileParser()
        parser.parse(body.decode("utf-8", errors="replace").splitlines())
        return parser


# ---- reading a body with limits ----

ROBOTS_MAX_BYTES = 512_000


class BodyTooLarge(Exception):
    pass


class BodyTimeout(Exception):
    pass


class UnsupportedEncoding(Exception):
    pass


def read_limited(response: httpx.Response, max_bytes: int, deadline: float, clock: Clock) -> bytes:
    """The response body, decompressed, at most max_bytes, read before `deadline` (clock.monotonic()).

    httpx's own timeout is per read and restarts with every chunk, so a server that drips a few bytes a second never
    timed out; the deadline is checked after every chunk. Decompression is done here with an output limit: httpx's
    iter_bytes() decompressed each chunk in full, so a 64 KB gzip chunk became 67 MB before the size check ran."""
    encoding = response.headers.get("content-encoding", "identity").lower().strip()
    if encoding in ("", "identity"):
        decoder = None
    elif encoding in ("gzip", "x-gzip"):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decoder = zlib.decompressobj()
    else:
        raise UnsupportedEncoding(f"content encoding {encoding}")
    if getattr(response, "_content", None) is not None:  # already in memory (an in-process transport): no stream
        content = response.content
        if len(content) > max_bytes:
            raise BodyTooLarge()
        return content
    body = bytearray()
    for chunk in response.iter_raw():
        if decoder is not None:
            try:
                data = decoder.decompress(chunk, max_bytes + 1 - len(body))
            except zlib.error as exc:
                raise UnsupportedEncoding("broken compressed body") from exc
            if decoder.unconsumed_tail:
                raise BodyTooLarge()
        else:
            data = chunk
        body += data
        if len(body) > max_bytes:
            raise BodyTooLarge()
        if clock.monotonic() > deadline:
            raise BodyTimeout()
    return bytes(body)


# ---- the search provider's copy of a page ----

# Our fetch failed for a temporary or access reason: the search provider's copy of the same page may be used. Never for
# robots (the site asked not to be read), paywalls, unsafe URLs or pages that are not text.
SEARCH_TEXT_STATUSES = frozenset({"http_error", "timeout", "blocked", "error"})


def page_from_search_text(url: str, title: str, text: str, config: ResearchConfig) -> PageResult | None:
    """The page as the search provider read it (Tavily raw content), through the same quality gates as a fetched page;
    None when there is no text or it does not pass them."""
    if not text.strip():
        return None
    page = extract(url, url, text.encode("utf-8"), "text", config, http_status=None)
    if page.status != "ok":
        return None
    return page.model_copy(update={"title": " ".join(title.split())})


# ---- extraction and quality gates ----


def extract(
    url: str, final: str, body: bytes, kind: str, config: ResearchConfig, http_status: int | None = 200
) -> PageResult:
    """Turn a downloaded body into a PageResult, applying the quality gates."""
    published: str | None = None
    try:
        if kind == "pdf":
            title, text = _pdf_text(body, config.page_max_pdf_pages)
        elif kind == "html":
            title, text, published = _html_text(body, final)
        else:
            title, text = "", body.decode("utf-8", errors="replace")
    except Exception as exc:  # broken markup or PDFs raise many kinds of errors
        logger.info("Extraction failed for %s: %s", url[:200], type(exc).__name__)
        return _failure(url, final, "error", http_status=http_status, reason="text could not be extracted")

    text = normalise_text(text)
    title = " ".join(title.split())
    if FILE_NAME_TITLE.search(title):
        title = ""
    status, reason = quality_gate(title, text, config)
    if status != "ok":
        return _failure(url, final, status, http_status=http_status, reason=reason)  # type: ignore[arg-type]
    return PageResult(
        url=url,
        final_url=canonical_url(final, keep_www=True),  # the address readers can open
        status="ok",
        http_status=http_status,
        title=title,
        text=text,
        published=published,
        content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )


def quality_gate(title: str, text: str, config: ResearchConfig) -> tuple[str, str]:
    # Bot-check words are looked for in the title and in short pages only: a long article may well mention
    # "access denied" or "captcha" in its text.
    checked = f"{title}\n{text}" if len(text) < BOT_CHECK_MAX_CHARS else title
    if any(phrase in checked.lower() for phrase in BLOCK_PHRASES):
        return "blocked", "bot check page"
    if len(text) < MIN_TEXT_CHARS:
        return "empty", f"only {len(text)} characters of text"
    if len(text) < PAYWALL_MAX_CHARS and any(phrase in text.lower() for phrase in PAYWALL_PHRASES):
        return "paywall", "paywalled"
    if config.languages == "en":
        words = [w.lower() for w in WORDS.findall(text)]
        if len(words) >= MIN_WORDS_FOR_LANGUAGE:
            share = sum(w in STOPWORDS for w in words) / len(words)
            if share < MIN_STOPWORD_SHARE:
                return "unsupported_language", "not English"
    return "ok", ""


def normalise_text(text: str) -> str:
    """No control characters, single spaces, one paragraph per block, blocks separated by a blank line."""
    cleaned = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    paragraphs = (" ".join(line.split()) for line in re.split(r"\n+", cleaned))
    return "\n\n".join(p for p in paragraphs if p)


def _html_text(body: bytes, url: str) -> tuple[str, str, str | None]:
    # bytes, not a UTF-8 decode: trafilatura detects the page's own encoding (windows-1252, Latin-1, Shift_JIS, ...)
    html = trafilatura.load_html(body)
    if html is None:
        return "", "", None
    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=True, favor_precision=True)
    metadata = trafilatura.extract_metadata(html, default_url=url)
    title = getattr(metadata, "title", None) or ""
    published = getattr(metadata, "date", None) or None
    return title, text or "", published


def _pdf_text(body: bytes, max_pages: int) -> tuple[str, str]:
    pdf = PdfReader(io.BytesIO(body))
    if pdf.is_encrypted and not pdf.decrypt(""):
        raise ValueError("password protected")
    pages = [page.extract_text() or "" for page in pdf.pages[:max_pages]]
    title = (pdf.metadata.title if pdf.metadata else None) or ""
    return str(title), tidy_pdf_text("\n\n".join(pages))


def tidy_pdf_text(text: str) -> str:
    """PDF text as one paragraph per line (pypdf breaks every printed line). A hyphen at a line end is joined only
    when the joined word appears elsewhere in the text ("electri-/city"), otherwise kept ("two-/wheeler")."""
    words = set(re.findall(r"\w+", text.lower()))

    def rejoin(match: re.Match[str]) -> str:
        left, right = match.groups()
        return left + right if (left + right).lower() in words else f"{left}-{right}"

    text = LINE_END_HYPHEN.sub(rejoin, text)
    paragraphs = (" ".join(block.split()) for block in re.split(r"\n\s*\n", text))
    return "\n".join(p for p in paragraphs if p)


def _content_kind(content_type: str, url: str) -> str | None:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in HTML_TYPES:
        return "html"
    if mime == "application/pdf":
        return "pdf"
    if mime == "text/plain":
        return "text"
    if mime in ("application/octet-stream", "binary/octet-stream") and urlsplit(url).path.lower().endswith(".pdf"):
        return "pdf"
    return None


def _failure(url: str, final: str, status: str, http_status: int | None = None, reason: str = "") -> PageResult:
    return PageResult(
        url=url,
        final_url=canonical_url(final) if final.startswith(("http://", "https://")) else final,
        status=status,  # type: ignore[arg-type]
        http_status=http_status,
        reason=reason,
    )


# ---- duplicates ----


class ContentDeduper:
    """Per run: a page is a duplicate when another URL with the same content hash was accepted before, or when 90% or
    more of its 5-word sequences match a page accepted at another URL (syndicated copies often differ in a word or
    two). The same URL again (a page found by a second section) is not a duplicate: the registry gives it its old
    source id and the second section picks its own passages."""

    THRESHOLD = 0.9

    def __init__(self) -> None:
        self._accepted: dict[str, tuple[str, frozenset[int]]] = {}  # canonical url -> (content hash, shingles)
        self._lock = threading.Lock()

    def is_duplicate(self, result: PageResult) -> bool:
        url = canonical_url(result.final_url or result.url)
        shingles = _shingles(result.text)
        with self._lock:
            if url in self._accepted:
                return False
            for content_hash, other in self._accepted.values():
                if result.content_hash and result.content_hash == content_hash:
                    return True
                if shingles and other and len(shingles & other) / len(shingles | other) >= self.THRESHOLD:
                    return True
            self._accepted[url] = (result.content_hash, shingles)
            return False


def _shingles(text: str) -> frozenset[int]:
    words = re.findall(r"[a-z0-9]+", text[:20000].lower())
    if len(words) < 30:
        return frozenset()
    return frozenset(hash(tuple(words[i : i + 5])) for i in range(len(words) - 4))


# ---- the convenience entry point ----


def page_cache(config: ResearchConfig) -> DiskCache:
    return DiskCache(config.cache_dir / "pages", config.cache_ttl_hours, config.cache_mode)


def fetch_page(
    url: str,
    config: ResearchConfig,
    *,
    fetcher: HttpFetcher | None = None,
    cache: DiskCache | None = None,
    budget: RunBudget | None = None,
    counters: MutableMapping[str, float] | None = None,
) -> PageResult:
    """Cache, then safety, then fetch, extraction and gates. Real fetches count against max_total_fetches (raises
    BudgetExceeded); cache hits and unsafe URLs do not."""
    key = f"page|v{READER_VERSION}|{canonical_url(url)}"
    if cache is not None:
        cached = cache.get(key)
        if cached is not None:
            try:
                return PageResult.model_validate(cached)
            except ValueError:
                pass
        if cache.frozen:  # the evaluation's frozen cache: a page that was not saved is not read live
            if counters is not None:
                counters["frozen_misses"] = counters.get("frozen_misses", 0) + 1
            return _failure(url, url, "error", reason="not in the frozen cache")
    safe, reason = is_public_url(url, resolve=False)  # the fetcher checks the resolved addresses on every hop
    if not safe:
        return _failure(url, url, "unsafe_url", reason=reason)
    if budget is not None:
        budget.spend("fetches")
    if counters is not None:
        counters["fetches"] = counters.get("fetches", 0) + 1
    result = (fetcher or HttpFetcher(config)).fetch(url)
    if cache is not None and _cacheable(result):
        cache.put(key, result.model_dump())
    return result


def _cacheable(result: PageResult) -> bool:
    if result.status in PERMANENT_STATUSES:
        return True
    if result.status in ("blocked", "http_error") and result.http_status is not None:
        return result.http_status < 500 and result.http_status not in TEMPORARY_HTTP
    return False
