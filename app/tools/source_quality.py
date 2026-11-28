"""Phase 2 quality: how much a site can be trusted as evidence, used to rank search hits before pages are read.

    from app.tools.source_quality import quality_tier

    quality_tier("https://www.who.int/news/item/x")       # 1  (official, research or major publisher)
    quality_tier("https://randomblog.example/post")       # 0  (unknown: neutral)
    quality_tier("https://xyz.blogspot.com/2024/post")    # -1 (user-generated or content farm)

Search engines rank by popularity and SEO, not by reliability: in real runs most cited pages were marketing blogs.
filter_hits() moves trusted hits up and weak hits down by RANK_SHIFT places each; it never removes a page (a weak
page is still better than no page for a niche topic). Pages that are never citable evidence are blocked in
search.BLOCKED_DOMAINS instead.

The lists are deliberately short and general (official suffixes, international bodies, research publishers, wire
services and large newspapers). Teams can extend them without code changes: RA_TRUSTED_DOMAINS and
RA_LOW_QUALITY_DOMAINS (comma-separated, a domain matches itself and its subdomains).
"""

from __future__ import annotations

from urllib.parse import urlsplit

HIGH, NEUTRAL, LOW = 1, 0, -1
RANK_SHIFT = 3  # places a trusted hit moves up (and a weak hit moves down) in a query's ranking

# Host suffixes of official and academic bodies (".gov.in", ".ac.uk" and friends are covered by the labels below).
TRUSTED_SUFFIX_LABELS = ("gov", "edu", "int", "mil", "ac", "nic", "gouv", "gob", "govt")

TRUSTED_DOMAINS = (
    # international bodies and statistics
    "un.org", "who.int", "worldbank.org", "imf.org", "oecd.org", "wto.org", "iea.org", "irena.org", "ilo.org",
    "unesco.org", "unicef.org", "europa.eu", "ecb.europa.eu", "bis.org", "adb.org", "weforum.org", "ipcc.ch",
    "data.gov", "ourworldindata.org", "pewresearch.org", "census.gov",
    # research publishers and indexes
    "nature.com", "science.org", "sciencedirect.com", "springer.com", "link.springer.com", "wiley.com",
    "tandfonline.com", "ieee.org", "acm.org", "arxiv.org", "nih.gov", "ncbi.nlm.nih.gov", "plos.org", "mdpi.com",
    "frontiersin.org", "thelancet.com", "nejm.org", "bmj.com", "jamanetwork.com", "cell.com", "ssrn.com",
    "semanticscholar.org", "brookings.edu", "rand.org", "nber.org", "cfr.org", "chathamhouse.org",
    # reference
    "wikipedia.org", "britannica.com",
    # wire services, major newspapers and business press
    "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "economist.com", "ft.com", "bloomberg.com", "wsj.com",
    "nytimes.com", "washingtonpost.com", "theguardian.com", "cnbc.com", "forbes.com", "npr.org", "aljazeera.com",
    "thehindu.com", "livemint.com", "business-standard.com", "economictimes.indiatimes.com",
    "hindustantimes.com", "indianexpress.com", "moneycontrol.com", "scmp.com", "nikkei.com", "dw.com",
    # established consultancies and research firms (their reports are widely cited)
    "mckinsey.com", "bcg.com", "bain.com", "deloitte.com", "pwc.com", "kpmg.com", "ey.com", "accenture.com",
    "gartner.com", "statista.com", "niti.gov.in", "rbi.org.in", "sebi.gov.in", "pib.gov.in",
)

LOW_QUALITY_DOMAINS = (
    # user-generated, Q&A, homework and document dumps: not reliable evidence on their own
    "quora.com", "answers.com", "brainly.com", "brainly.in", "studocu.com", "coursehero.com", "scribd.com",
    "slideshare.net", "chegg.com", "medium.com", "blogspot.com", "wordpress.com", "tumblr.com", "substack.com",
    "weebly.com", "wixsite.com", "hubpages.com", "ezinearticles.com", "prezi.com", "issuu.com", "academia.edu",
    "researchgate.net", "fandom.com", "wikihow.com",
)


def _split(value: str) -> tuple[str, ...]:
    return tuple(d.strip().lower().removeprefix("www.") for d in value.split(",") if d.strip())


def _matches(host: str, domains: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith(f".{d}") for d in domains)


def quality_tier(url: str, trusted: str = "", low: str = "") -> int:
    """1 trusted, 0 unknown, -1 weak. `trusted` and `low` are extra comma-separated domains from the config;
    an explicit entry there wins over the built-in lists."""
    host = (urlsplit(url.strip()).hostname or "").lower().removeprefix("www.")
    if not host:
        return LOW
    extra_trusted, extra_low = _split(trusted), _split(low)
    if _matches(host, extra_low):
        return LOW
    if _matches(host, extra_trusted):
        return HIGH
    if _matches(host, LOW_QUALITY_DOMAINS):
        return LOW
    if _matches(host, TRUSTED_DOMAINS):
        return HIGH
    labels = host.split(".")
    # "who.int", "mit.edu", "india.gov.in", "ox.ac.uk", "meity.nic.in": an official label right before the
    # country code (or as the top-level domain itself)
    if labels[-1] in TRUSTED_SUFFIX_LABELS or (len(labels) >= 3 and labels[-2] in TRUSTED_SUFFIX_LABELS):
        return HIGH
    return NEUTRAL
