import json

import httpx
import pytest

from app.agents.research.budgets import RunBudget
from app.agents.research.errors import BudgetExceeded
from app.agents.research.schemas import PageResult
from app.tools import reader as reader_module
from app.tools.cache import DiskCache
from app.tools.netsafe import is_public_url
from app.tools.reader import ContentDeduper, HttpFetcher, extract, fetch_page, page_cache, tidy_pdf_text
from tests.research.fakes import FIXTURES, FakeClock

PUBLIC_IP = "93.184.216.34"


def html_fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def make_pdf(lines: list[str], title: str = "") -> bytes:
    """A small, valid one-page PDF with `lines` of text (Helvetica) and an optional title in its metadata."""

    def escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", r"\(").replace(")", r"\)")

    stream = "BT /F1 10 Tf 40 780 Td 13 TL " + " ".join(f"({escape(line)}) '" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Title ({escape(title)}) >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets).encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


PDF_LINES = [
    "Testland Electric Mobility Outlook: registrations of electric scooters rose from",
    "151,000 in 2022 to 412,000 in 2025, and electric models now account for a fifth",
    "of all scooter sales in the country, according to the vehicle registry of Testland.",
    "Three factors drive the growth: the purchase subsidy, falling battery prices and the",
    "low running costs of battery scooters compared with petrol ones. The subsidy ends in",
    "March 2027, and the report expects growth to slow from 38% to about 15% a year after",
    "that, with total sales still passing half a million units in the year 2027 as well.",
]


class Site:
    """A fake web: path -> (status, headers, body). Records every request."""

    def __init__(self, pages: dict[str, tuple[int, dict, bytes]]):
        self.pages = pages
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = str(request.url)
        if key not in self.pages:
            return httpx.Response(404, headers={"content-type": "text/html"}, content=b"<p>not found</p>")
        status, headers, body = self.pages[key]
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, headers=headers, content=body)


def html(body: bytes) -> tuple[int, dict, bytes]:
    return 200, {"content-type": "text/html; charset=utf-8"}, body


def fetcher_for(site, config, clock=None, resolver=None) -> HttpFetcher:
    return HttpFetcher(
        config,
        client=httpx.Client(transport=httpx.MockTransport(site)),
        resolver=resolver or (lambda host: [PUBLIC_IP]),
        clock=clock or FakeClock(),
    )


@pytest.fixture
def cfg(config):
    return config.with_overrides(respect_robots=False)


# ---- statuses ----


def test_an_article_is_read_with_title_and_paragraphs(cfg):
    site = Site({"https://example.com/news/scooters": html(html_fixture("article.html"))})

    page = fetcher_for(site, cfg).fetch("https://example.com/news/scooters")

    assert page.status == "ok" and page.http_status == 200
    assert page.title == "Electric scooters take over Testland's cities"
    assert "412,000 units" in page.text and "\n\n" in page.text
    assert "Share this article" not in page.text and len(page.content_hash) == 64
    assert site.requests[0].headers["User-Agent"].startswith("ResearchPilot/0.1 (student project")


@pytest.mark.parametrize(
    ("status", "expected"),
    [(404, "http_error"), (410, "http_error"), (500, "http_error"), (400, "http_error"), (403, "blocked"),
     (401, "blocked"), (402, "blocked"), (429, "blocked"), (999, "blocked")],
)  # fmt: skip
def test_http_errors_map_to_statuses(cfg, status, expected):
    site = Site({"https://example.com/x": (status, {"content-type": "text/html"}, b"<p>no</p>")})

    page = fetcher_for(site, cfg).fetch("https://example.com/x")

    assert (page.status, page.http_status, page.text) == (expected, status, "")


def test_a_slow_response_is_a_timeout(cfg):
    site = Site({"https://example.com/slow": (200, {}, httpx.ReadTimeout("slow"))})

    assert fetcher_for(site, cfg).fetch("https://example.com/slow").status == "timeout"


def test_redirects_are_followed_up_to_five_and_a_chain_of_six_is_an_error(cfg):
    def chain(length: int) -> Site:
        pages = {f"https://example.com/r{n}": (302, {"location": f"/r{n + 1}"}, b"") for n in range(length)}
        pages[f"https://example.com/r{length}"] = html(html_fixture("article.html"))
        return Site(pages)

    ok = fetcher_for(chain(5), cfg).fetch("https://example.com/r0")
    too_long = fetcher_for(chain(6), cfg).fetch("https://example.com/r0")

    assert ok.status == "ok" and ok.final_url == "https://example.com/r5" and ok.url == "https://example.com/r0"
    assert too_long.status == "error" and "redirects" in too_long.reason


@pytest.mark.parametrize("target", ["http://169.254.169.254/latest/meta-data/", "http://localhost/admin"])
def test_a_redirect_to_an_internal_address_is_never_followed(cfg, target):
    site = Site({"https://example.com/x": (302, {"location": target}, b"")})

    page = fetcher_for(site, cfg).fetch("https://example.com/x")

    assert page.status == "unsafe_url"
    assert [str(r.url) for r in site.requests] == ["https://example.com/x"]


def test_a_host_that_resolves_to_a_private_address_is_not_fetched(cfg):
    site = Site({})

    page = fetcher_for(site, cfg, resolver=lambda host: ["10.0.0.7"]).fetch("https://intranet.example.com/")

    assert page.status == "unsafe_url" and site.requests == []


@pytest.mark.parametrize(
    ("url", "public"),
    [
        ("http://10.1.2.3/", False),
        ("http://172.16.5.4/", False),
        ("http://192.168.1.1/", False),
        ("http://127.0.0.1:8000/", False),
        ("http://169.254.169.254/", False),
        ("http://0.0.0.0/", False),
        ("http://224.0.0.1/", False),
        ("http://[::1]/", False),
        ("http://[fe80::1]/", False),
        ("http://[::ffff:127.0.0.1]/", False),
        ("http://localhost/", False),
        ("http://api.localhost/", False),
        ("http://user:pass@example.com/", False),
        ("ftp://example.com/file", False),
        ("file:///etc/passwd", False),
        (f"http://{PUBLIC_IP}/", True),
        ("https://example.com/", True),
    ],
)
def test_is_public_url_table(url, public):
    assert is_public_url(url, resolver=lambda host: [PUBLIC_IP])[0] is public


def test_a_name_that_resolves_to_a_private_address_is_not_public():
    assert is_public_url("http://sneaky.example/", resolver=lambda host: [PUBLIC_IP, "127.0.0.1"]) == (
        False,
        "loopback",
    )

    def no_dns(host):
        raise OSError("no such host")

    assert is_public_url("http://missing.example/", resolver=no_dns) == (False, "host_not_found")


def test_a_body_over_the_cap_is_too_large(cfg):
    small = cfg.with_overrides(page_max_bytes=1000)
    site = Site({"https://example.com/big": html(b"<p>" + b"x" * 5000 + b"</p>")})

    assert fetcher_for(site, small).fetch("https://example.com/big").status == "too_large"


@pytest.mark.parametrize("content_type", ["image/png", "application/zip", ""])
def test_other_content_types_are_unsupported(cfg, content_type):
    site = Site({"https://example.com/x": (200, {"content-type": content_type}, b"\x89PNG")})

    assert fetcher_for(site, cfg).fetch("https://example.com/x").status == "unsupported_type"


@pytest.mark.parametrize(
    ("fixture", "status"),
    [("js_shell.html", "empty"), ("paywall.html", "paywall"), ("captcha.html", "blocked")],
)
def test_quality_gates(cfg, fixture, status):
    site = Site({"https://example.com/p": html(html_fixture(fixture))})

    page = fetcher_for(site, cfg).fetch("https://example.com/p")

    assert page.status == status and page.text == ""


def test_french_text_is_an_unsupported_language(cfg):
    paragraph = (
        "Les ventes de trottinettes électriques ont fortement augmenté cette année dans toutes les grandes villes "
        "du pays, portées par une subvention généreuse versée par le gouvernement aux acheteurs particuliers."
    )
    body = "".join(f"<p>{paragraph} Paragraphe numéro {n}.</p>" for n in range(5)).encode()
    site = Site({"https://example.fr/p": html(b"<html><body><article>" + body + b"</article></body></html>")})

    assert fetcher_for(site, cfg).fetch("https://example.fr/p").status == "unsupported_language"


def test_a_long_article_that_mentions_captcha_is_still_read(config):
    text = " ".join(f"Sentence {n} about how websites use a captcha to stop spam bots on forms." for n in range(40))
    page = extract("https://e.com/a", "https://e.com/a", f"<html><body><p>{text}</p></body></html>".encode(), "html",
                   config)  # fmt: skip

    assert page.status == "ok"


def test_robots_txt_is_obeyed(config):
    site = Site(
        {
            "https://example.com/robots.txt": (
                200,
                {"content-type": "text/plain"},
                b"User-agent: *\nDisallow: /private",
            ),
            "https://example.com/public": html(html_fixture("article.html")),
        }
    )
    fetcher = fetcher_for(site, config)

    assert fetcher.fetch("https://example.com/private/report").status == "robots"
    assert fetcher.fetch("https://example.com/public").status == "ok"
    assert [str(r.url) for r in site.requests].count("https://example.com/robots.txt") == 1  # cached per host


def test_a_missing_robots_file_means_allowed(config):
    site = Site({"https://example.com/a": html(html_fixture("article.html"))})

    assert fetcher_for(site, config).fetch("https://example.com/a").status == "ok"


# ---- PDFs and text ----


def test_a_pdf_gives_text_with_its_lines_joined(cfg):
    site = Site(
        {"https://example.com/r.pdf": (200, {"content-type": "application/pdf"}, make_pdf(PDF_LINES, "Outlook"))}
    )

    page = fetcher_for(site, cfg).fetch("https://example.com/r.pdf")

    assert page.status == "ok" and page.title == "Outlook"
    assert "rose from 151,000 in 2022" in page.text


def test_a_pdf_sent_as_a_generic_download_is_read(cfg):
    pdf = make_pdf(PDF_LINES)
    site = Site({"https://example.com/r.pdf?v=2": (200, {"content-type": "application/octet-stream"}, pdf)})

    assert fetcher_for(site, cfg).fetch("https://example.com/r.pdf?v=2").status == "ok"


def test_a_broken_pdf_is_an_error_not_an_exception(cfg):
    site = Site({"https://example.com/b.pdf": (200, {"content-type": "application/pdf"}, b"%PDF-1.4 broken")})

    assert fetcher_for(site, cfg).fetch("https://example.com/b.pdf").status == "error"


def test_plain_text_is_read_as_it_is(cfg):
    text = (FIXTURES / "pdf_like.txt").read_bytes()
    site = Site({"https://example.com/t.txt": (200, {"content-type": "text/plain; charset=utf-8"}, text)})

    page = fetcher_for(site, cfg).fetch("https://example.com/t.txt")

    assert page.status == "ok" and page.text.startswith("Testland Electric Mobility Outlook 2026\n\nExecutive summary")


@pytest.mark.parametrize(
    ("raw", "tidy"),
    [
        ("Demand for electri-\ncity rose. Electricity is cheap.", "Demand for electricity rose. Electricity is cheap."),
        ("Electric two-\nwheeler sales rose.", "Electric two-wheeler sales rose."),
        ("One\nline\n\nTwo", "One line\nTwo"),
    ],
)
def test_tidy_pdf_text(raw, tidy):
    assert tidy_pdf_text(raw) == tidy


def test_control_characters_are_stripped(config):
    body = ("Clean text about scooters in Testland and how people use them. " * 10 + "\x07\x1b").encode()

    page = extract("https://e.com/a", "https://e.com/a", body, "text", config)

    assert page.status == "ok" and "\x07" not in page.text and "\x1b" not in page.text


def test_fetch_never_raises(cfg):
    site = Site({"https://example.com/boom": (200, {}, RuntimeError("transport exploded"))})

    assert fetcher_for(site, cfg).fetch("https://example.com/boom").status == "error"


# ---- politeness ----


def test_requests_to_one_site_are_spaced_by_the_domain_delay(cfg):
    clock = FakeClock()
    site = Site({f"https://example.com/{n}": html(html_fixture("article.html")) for n in range(2)})
    fetcher = fetcher_for(site, cfg, clock=clock)

    fetcher.fetch("https://example.com/0")
    fetcher.fetch("https://example.com/1")

    assert clock.slept == [pytest.approx(1.0)]


# ---- cache and budget ----


def test_a_cache_hit_makes_no_http_call(cfg):
    site = Site({"https://example.com/a": html(html_fixture("article.html"))})
    fetcher, cache = fetcher_for(site, cfg), page_cache(cfg)

    first = fetch_page("https://example.com/a", cfg, fetcher=fetcher, cache=cache)
    second = fetch_page("https://www.example.com/a/", cfg, fetcher=fetcher, cache=cache)

    assert first == second and len(site.requests) == 1


def test_temporary_failures_are_not_cached_and_permanent_ones_are(cfg):
    site = Site(
        {
            "https://example.com/busy": (503, {"content-type": "text/html"}, b""),
            "https://example.com/gone": (404, {"content-type": "text/html"}, b""),
        }
    )
    fetcher, cache = fetcher_for(site, cfg), page_cache(cfg)

    for _ in range(2):
        fetch_page("https://example.com/busy", cfg, fetcher=fetcher, cache=cache)
        fetch_page("https://example.com/gone", cfg, fetcher=fetcher, cache=cache)

    urls = [str(r.url) for r in site.requests]
    assert urls.count("https://example.com/busy") == 2 and urls.count("https://example.com/gone") == 1


def test_readonly_cache_never_writes_and_off_never_reads(cfg, tmp_path):
    readonly = DiskCache(tmp_path / "c", mode="readonly")
    readonly.put("k", {"a": 1})
    assert readonly.get("k") is None and not (tmp_path / "c").exists()

    DiskCache(tmp_path / "c").put("k", {"a": 1})
    assert readonly.get("k") == {"a": 1}
    assert DiskCache(tmp_path / "c", mode="off").get("k") is None


def test_a_corrupt_or_expired_cache_file_is_ignored(tmp_path):
    clock = {"now": 1000.0}
    cache = DiskCache(tmp_path / "c", ttl_hours=1, now=lambda: clock["now"])
    cache.put("k", [1, 2])
    assert cache.get("k") == [1, 2]

    clock["now"] += 3601
    assert cache.get("k") is None  # expired

    cache.path("k").write_text("{not json", encoding="utf-8")
    assert cache.get("k") is None
    cache.path("k").write_text(json.dumps({"key": "other", "value": 1}), encoding="utf-8")
    assert cache.get("k") is None
    assert not list((tmp_path / "c").glob(".tmp-*"))  # no temporary files left behind


def test_fetches_count_against_the_budget_and_cache_hits_do_not(cfg):
    small = cfg.with_overrides(max_total_fetches=1)
    site = Site({f"https://example.com/{n}": html(html_fixture("article.html")) for n in range(2)})
    fetcher, cache, budget, counters = fetcher_for(site, small), page_cache(small), RunBudget("r", small), {}

    fetch_page("https://example.com/0", small, fetcher=fetcher, cache=cache, budget=budget, counters=counters)
    fetch_page("https://example.com/0", small, fetcher=fetcher, cache=cache, budget=budget, counters=counters)
    with pytest.raises(BudgetExceeded):
        fetch_page("https://example.com/1", small, fetcher=fetcher, cache=cache, budget=budget, counters=counters)
    assert counters == {"fetches": 1}


def test_an_unsafe_url_is_refused_before_any_fetch_or_budget(cfg):
    budget = RunBudget("r", cfg)

    page = fetch_page("http://127.0.0.1/admin", cfg, fetcher=fetcher_for(Site({}), cfg), budget=budget)

    assert page.status == "unsafe_url" and budget.counts["fetches"] == 0


# ---- duplicates ----


def page_from(name: str, config) -> PageResult:
    return extract(f"https://example.com/{name}", f"https://example.com/{name}", html_fixture(name), "html", config)


def test_duplicate_and_near_duplicate_pages_are_detected(config):
    deduper = ContentDeduper()
    a, b, article = page_from("dup_a.html", config), page_from("dup_b.html", config), page_from("article.html", config)

    assert a.content_hash != b.content_hash  # "enquiries" vs "inquiries"
    assert deduper.is_duplicate(a) is False
    assert deduper.is_duplicate(b) is True
    assert deduper.is_duplicate(article) is False
    assert deduper.is_duplicate(article) is False  # the same URL again (another section found it): not a copy
    moved = article.model_copy(
        update={"url": "https://mirror.example.org/x", "final_url": "https://mirror.example.org/x"}
    )
    assert deduper.is_duplicate(moved) is True  # the same text at another URL


def test_reader_version_is_part_of_the_cache_key():
    assert reader_module.READER_VERSION >= 3


def test_a_frozen_cache_reads_saved_pages_and_never_fetches_a_missing_one(cfg, tmp_path):
    # PR #30 review: the v1/v2 evaluation must not read the live web when a page is not saved ("readonly" did)
    from tests.research.fakes import FakeFetcher

    fetcher = FakeFetcher()
    fetcher.add("https://example.com/saved", "Saved text about scooters.")
    fetch_page("https://example.com/saved", cfg, fetcher=fetcher, cache=DiskCache(tmp_path / "pages"))
    frozen = DiskCache(tmp_path / "pages", mode="frozen")
    fetcher.add("https://example.com/missing", "Live text that must not be read.")
    fetcher.fetched.clear()
    counters: dict[str, float] = {}

    saved = fetch_page("https://example.com/saved", cfg, fetcher=fetcher, cache=frozen, counters=counters)
    missing = fetch_page("https://example.com/missing", cfg, fetcher=fetcher, cache=frozen, counters=counters)

    assert saved.status == "ok" and saved.text == "Saved text about scooters."
    assert missing.status == "error" and missing.reason == "not in the frozen cache" and missing.text == ""
    assert fetcher.fetched == [] and counters == {"frozen_misses": 1}
    frozen.put("k", {"a": 1})
    assert frozen.get("k") is None  # never writes either
