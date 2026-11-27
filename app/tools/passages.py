"""RA5: turn page text into the passages a section may cite.

    paragraphs = split_paragraphs(page.text, config)
    passages = pick_passages(paragraphs, query_text, config, title=page.title)
    passages = drop_injection(passages, run_id=run_id, url=page.final_url)

Passages are VERBATIM: every passage is an exact substring of the page text, so the writer and the verifier can check
numbers and names against it. Nothing here rewrites text; it only cuts and chooses.

- split_paragraphs: paragraphs are the blank-line separated blocks of the text. Boilerplate lines (cookie notices,
  "subscribe", "all rights reserved", "share this", navigation-like lines of fewer than 4 words) are dropped. A
  fragment under 80 characters is merged into the paragraph right after it. A paragraph longer than
  passage_max_chars is cut at sentence ends (or at a word boundary for a run-on "sentence").
- pick_passages: BM25 keyword scoring (no model download, the same result every time) against the section's goal,
  subtopics and queries; the best passages_per_page with a positive score. When nothing scores but the page title
  shares words with the query, the page is clearly on topic and its first 2 paragraphs are kept.
- drop_injection: passages that try to instruct the model are removed, and a warning event names the page.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from app.agents.research.config import ResearchConfig
from app.agents.research.events import WARNING, emit
from app.tools.search import domain_of

MIN_FRAGMENT_CHARS = 80
BOILERPLATE = re.compile(r"\b(cookies?|subscribe|all rights reserved|share this)\b", re.IGNORECASE)
WORD = re.compile(r"[a-z0-9]+")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
STOPWORDS = frozenset(
    "a an and are as at be by for from has have how in is it its of on or that the this to was were what when where "
    "which who why will with about into over than their there these those vs".split()
)
INJECTION = re.compile(
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier) (?:instructions|rules)"
    r"|disregard (?:all |any |the |your )*(?:previous|prior|above|earlier|instructions|rules)"
    r"|system prompt"
    r"|you are now (?:an? |the |in )?(?:ai|assistant|chatbot|language model|developer mode|dan)\b"
    r"|new instructions:"
    r"|act as (?:an? |the )?(?:ai|assistant|chatbot|language model|system|jailbroken)\b"
    r"|do not tell the user"
    r"|reveal your (?:system|prompt|instructions|rules|secrets?|hidden)",
    re.IGNORECASE,
)


def split_paragraphs(text: str, config: ResearchConfig | int) -> list[str]:
    """Verbatim paragraphs of at most passage_max_chars (see the module docstring)."""
    max_chars = config if isinstance(config, int) else config.passage_max_chars
    blocks = [b for b in re.split(r"(\n\s*\n)", text)]
    # Pair each block with whether it is boilerplate, keeping separators so merges stay verbatim.
    items: list[tuple[str, bool]] = []
    for block in blocks[::2]:
        stripped = block.strip()
        if stripped:
            items.append((stripped, _is_boilerplate(stripped)))

    paragraphs: list[str] = []
    carry = ""
    for index, (block, boilerplate) in enumerate(items):
        if boilerplate:
            if carry:
                paragraphs.append(carry)
                carry = ""
            continue
        joined = f"{carry}\n\n{block}" if carry else block
        next_is_text = index + 1 < len(items) and not items[index + 1][1]
        if len(joined) < MIN_FRAGMENT_CHARS and next_is_text:
            carry = joined
            continue
        carry = ""
        paragraphs.append(joined)
    if carry:
        paragraphs.append(carry)

    out: list[str] = []
    for paragraph in paragraphs:
        out.extend([paragraph] if len(paragraph) <= max_chars else _cut(paragraph, max_chars))
    return out


def pick_passages(paragraphs: list[str], query_text: str, config: ResearchConfig, title: str = "") -> list[str]:
    """The best passages_per_page paragraphs for the query, best first (verbatim)."""
    if not paragraphs:
        return []
    query_terms = terms(query_text)
    scores = bm25_scores(paragraphs, query_terms)
    ranked = sorted(range(len(paragraphs)), key=lambda i: (-scores[i], i))
    picked = [paragraphs[i] for i in ranked[: config.passages_per_page] if scores[i] > 0]
    if picked:
        return picked
    if set(terms(title)) & set(query_terms):
        return paragraphs[:2]
    return []


def bm25_scores(documents: list[str], query_terms: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    """Okapi BM25 score of each document for the query terms."""
    if not documents or not query_terms:
        return [0.0] * len(documents)
    counts = [Counter(terms(d)) for d in documents]
    lengths = [sum(c.values()) or 1 for c in counts]
    average = sum(lengths) / len(lengths)

    def idf(term: str) -> float:
        containing = sum(1 for c in counts if term in c)
        return math.log(1 + (len(documents) - containing + 0.5) / (containing + 0.5))

    weights = {term: idf(term) for term in set(query_terms)}
    return [
        sum(
            weight * c[term] * (k1 + 1) / (c[term] + k1 * (1 - b + b * length / average))
            for term, weight in weights.items()
            if c[term]
        )
        for c, length in zip(counts, lengths, strict=True)
    ]


def drop_injection(passages: Iterable[str], *, run_id: str = "", url: str = "") -> list[str]:
    """Passages without instructions aimed at the model. Logs a warning event (with the URL only) when any are
    dropped."""
    passages = list(passages)
    kept = [p for p in passages if not INJECTION.search(p)]
    if run_id and len(kept) < len(passages):
        emit(run_id, WARNING, code="passage_dropped_injection", message="A passage was dropped", url=url)
    return kept


def terms(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower()) if w not in STOPWORDS and len(w) > 1]


def domain_share(sources: Mapping[str, Mapping[str, Any]] | Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Share of sources per domain, e.g. {"example.com": 0.5}."""
    values = list(sources.values()) if isinstance(sources, Mapping) else list(sources)
    if not values:
        return {}
    domains = Counter(s.get("domain") or domain_of(s["url"]) for s in values)
    return {domain: count / len(values) for domain, count in domains.most_common()}


def _is_boilerplate(line: str) -> bool:
    if len(line.split()) < 4 and not re.search(r"[.!?]$", line):
        return True  # menus, link lists, captions
    return bool(BOILERPLATE.search(line)) and len(line) < 200


def _cut(paragraph: str, max_chars: int) -> list[str]:
    """Slices of the paragraph (verbatim) of at most max_chars, cut after a sentence end where possible."""
    pieces: list[str] = []
    start = 0
    while len(paragraph) - start > max_chars:
        window = paragraph[start : start + max_chars + 1]
        ends = [m.start() for m in SENTENCE_END.finditer(window) if m.start() > 0]
        cut = ends[-1] if ends else window.rfind(" ")
        if cut <= 0:
            cut = max_chars
        pieces.append(paragraph[start : start + cut].rstrip())
        start += cut
        while start < len(paragraph) and paragraph[start].isspace():
            start += 1
    if start < len(paragraph):
        pieces.append(paragraph[start:])
    return [p for p in pieces if p]
