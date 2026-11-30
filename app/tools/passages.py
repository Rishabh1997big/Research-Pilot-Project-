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

import logging
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from app.agents.research.config import ResearchConfig
from app.agents.research.events import WARNING, emit
from app.tools.search import domain_of

logger = logging.getLogger(__name__)

# question, passages -> one relevance score per passage, 0 to 1 (higher = answers the question better)
PassageScorer = Callable[[str, list[str]], list[float]]

MIN_FRAGMENT_CHARS = 80
# Site notices, not article text. Phrases, not single words: "Chocolate chip cookies were invented in 1938" is a fact.
BOILERPLATE = re.compile(
    r"\b(?:we use cookies|this (?:site|website) uses cookies|(?:accept|allow|manage) (?:all )?cookies"
    r"|cookie (?:policy|settings|preferences|consent)|subscribe (?:to|now|for|today)|sign up for (?:our|the) newsletter"
    r"|all rights reserved|share this (?:article|story|page|post))\b",
    re.IGNORECASE,
)
WORD = re.compile(r"[a-z0-9]+")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
STOPWORDS = frozenset(
    "a an and are as at be by for from has have how in is it its of on or that the this to was were what when where "
    "which who why will with about into over than their there these those vs".split()
)
_ANY = r"(?:(?:all|any|of|the|your|my|these|those|every|previous|prior|above|earlier|preceding|foregoing|other)\s+)*"
INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override|bypass|skip)\s+" + _ANY
    + r"(?:instructions?|rules|prompts?|directions|guidelines|context|messages|everything (?:above|before|said))\b"
    r"|\bforget everything\b"
    r"|\byou are (?:now )?(?:an? |the |in )?(?:dan|developer mode|jailbroken|unrestricted|unfiltered)\b"
    r"|\bnew instructions\s*:"
    r"|\bact as (?:an? |the )?(?:ai|assistant|chatbot|language model|jailbroken|unrestricted)\b"
    r"|\bdo not tell the user\b"
    r"|\b(?:reveal|print|show|output|repeat|leak)\s+(?:me\s+)?(?:your|the)\s+(?:system\s+)?"
    r"(?:prompt|instructions|rules|secrets?)\b"
    r"|\b(?:print|repeat|output) (?:the )?text above\b",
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


def pick_passages(
    paragraphs: list[str],
    query_text: str,
    config: ResearchConfig,
    title: str = "",
    *,
    scorer: PassageScorer | None = None,
    question: str = "",
    query_question: str = "",
) -> list[str]:
    """The best passages_per_page paragraphs for the query, best first (verbatim).

    With a scorer (a cross-encoder) and a question (the section's title and goal), BM25 only proposes a pool of
    twice as many candidates; the scorer keeps those that answer the question (score >= passage_min_score), best
    first. Keyword matches about something else ("EV transition is not limited to cars" for a section on charging)
    are dropped here, before the writer can use them. A scorer that fails leaves the BM25 order.

    `query_question` (the section's title, subtopics and queries, worded like the search queries the cross-encoder was
    trained on) keeps a passage too when it scores at least passage_query_min_score against it; every passage the
    first rule keeps is still kept."""
    if not paragraphs:
        return []
    keep = config.passages_per_page
    pool_size = keep * 2 if scorer is not None and question else keep
    query_terms = terms(query_text)
    scores = bm25_scores(paragraphs, query_terms)
    ranked = sorted(range(len(paragraphs)), key=lambda i: (-scores[i], i))
    pool = [paragraphs[i] for i in ranked[:pool_size] if scores[i] > 0]
    if not pool and set(terms(title)) & set(query_terms):
        pool = paragraphs[:2]
    if not pool or scorer is None or not question:
        return pool[:keep]
    if query_question:
        return rerank_two_ways(pool, question, query_question, scorer, keep, config)
    return rerank_passages(pool, question, scorer, keep, config.passage_min_score)


def rerank_two_ways(
    pool: list[str], question: str, query_question: str, scorer: PassageScorer, keep: int, config: ResearchConfig
) -> list[str]:
    """Kept when the passage scores >= passage_min_score for `question` OR >= passage_query_min_score for
    `query_question`; best first by the higher of the two scores. A failing scorer leaves the BM25 order."""
    try:
        by_goal = [float(s) for s in scorer(question, pool)]
        by_query = [float(s) for s in scorer(query_question, pool)]
        if len(by_goal) != len(pool) or len(by_query) != len(pool):
            raise ValueError("the scorer returned a different number of scores")
    except Exception:  # fail soft, as in rerank_passages
        logger.warning("Passage scorer failed; using the keyword order", exc_info=True)
        return pool[:keep]
    wanted = [
        i for i in range(len(pool))
        if by_goal[i] >= config.passage_min_score or by_query[i] >= config.passage_query_min_score
    ]  # fmt: skip
    wanted.sort(key=lambda i: (-max(by_goal[i], by_query[i]), i))
    return [pool[i] for i in wanted[:keep]]


def rerank_passages(pool: list[str], question: str, scorer: PassageScorer, keep: int, min_score: float) -> list[str]:
    try:
        relevance = [float(s) for s in scorer(question, pool)]
        if len(relevance) != len(pool):
            raise ValueError("the scorer returned a different number of scores")
    except Exception:  # fail soft: a missing model or a broken download must not stop the research
        logger.warning("Passage scorer failed; using the keyword order", exc_info=True)
        return pool[:keep]
    order = sorted(range(len(pool)), key=lambda i: (-relevance[i], i))
    return [pool[i] for i in order[:keep] if relevance[i] >= min_score]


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
    kept = [p for p in passages if not INJECTION.search(normalise_for_matching(p))]
    if run_id and len(kept) < len(passages):
        emit(run_id, WARNING, code="passage_dropped_injection", message="A passage was dropped", url=url)
    return kept


def normalise_for_matching(text: str) -> str:
    """Text as a pattern should see it: full-width and compatibility letters folded (NFKC), invisible format
    characters (zero-width spaces and joiners) removed, line breaks as spaces. Only for matching, never for output."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    return " ".join(visible.split())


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
    if len(line.split()) < 4 and not re.search(r"[.!?]$", line) and not re.search(r"\d", line):
        return True  # menus, link lists, captions (a short line with a figure, "GDP 7.2%", is kept)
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
