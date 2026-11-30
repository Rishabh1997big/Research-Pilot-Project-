"""Report chats: fix typos and shorthand in a question, using only words that appear in the report (no AI call).

    vocab = vocabulary(chunk_texts)                       # word -> how often it appears in the report
    correct("whats the markt share of top 5 cos", vocab)  # -> "what is the market share of top 5 companies"

Found in real chats: "markt", "helthcare" and "cos" made the search miss the section that answers, and the chat
replied "This is not in the report". A misspelt word is replaced only by a word of THIS report that is at most one
edit away (two for long words) and starts with the same letter, so a correction can never steer the question to a
different subject. The caller searches the question as typed AND as corrected and merges the results.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from functools import cache
from pathlib import Path

SHORTHAND = {
    "cos": "companies", "co": "company", "cos.": "companies", "mkt": "market", "mrkt": "market", "mkts": "markets",
    "genai": "generative ai", "gen-ai": "generative ai", "wat": "what", "wht": "what", "whats": "what is",
    "pct": "percent", "govt": "government", "gov": "government", "info": "information", "yr": "year", "yrs": "years",
    "approx": "approximately", "avg": "average", "b/w": "between", "btw": "between", "w/o": "without", "bn": "billion",
    "mn": "million", "k8s": "kubernetes", "q-comm": "quick commerce", "qcomm": "quick commerce", "u": "you",
    "ur": "your", "r": "are", "pls": "please", "plz": "please", "abt": "about", "tho": "though", "thru": "through",
}  # fmt: skip

# Words a question uses that the report may not: never "corrected" into report words.
COMMON = set(
    """a an and are as at be been but by can could did do does doing for from had has have how i if in into is it its
    me more most my no not of on or our please say says said should so tell than that the their them then there these
    they this those to too up us was we were what when where which who whom whose why will with would you your about
    give show list explain describe compare much many any some all each other according report reports section
    sections source sources question answer know want need like just also very really thing things stuff way does
    don't doesn't isn't aren't wasn't weren't whats what's hows how's main key overall summary summarise summarize
    difference different between biggest largest smallest best worst top first last next""".split()
)

ENGLISH_WORDS = Path(__file__).with_name("data") / "english_words.txt"


@cache
def english_words() -> frozenset[str]:
    """Real English words (data/english_words.txt): "hold" is not in a report but is not a typo either."""
    try:
        lines = ENGLISH_WORDS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return frozenset()  # without the list, only the report's own words and COMMON are protected
    return frozenset(w for w in lines if w and not w.startswith("#"))


WORD = re.compile(r"[a-z][a-z'\-./]*[a-z]|[a-z]", re.IGNORECASE)


def vocabulary(texts: Iterable[str]) -> Counter[str]:
    """Lowercase words (3+ letters) of the report and how often each appears."""
    counts: Counter[str] = Counter()
    for text in texts:
        counts.update(w for w in re.findall(r"[a-z][a-z\-]{2,}", text.lower()))
    return counts


def _distance(a: str, b: str, limit: int) -> int:
    """Edit distance with transpositions (optimal string alignment); returns limit + 1 as soon as it is exceeded."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous2: list[int] = []
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                current[j] = min(current[j], previous2[j - 2] + 1)
        if min(current) > limit:
            return limit + 1
        previous2, previous = previous, current
    return previous[-1]


def _best_match(word: str, vocab: Counter[str]) -> str | None:
    """The report word closest to `word` (same first letter), or None when there is none or two tie."""
    limit = 1 if len(word) <= 5 else 2
    found: list[tuple[int, int, str]] = []
    for candidate, count in vocab.items():
        if candidate[0] != word[0] or abs(len(candidate) - len(word)) > limit:
            continue
        if candidate.startswith(word) or word.startswith(candidate):
            return None  # another form of the same word ("faster"/"fast", "population"/"populations"), not a typo
        distance = _distance(word, candidate, limit)
        if distance <= limit:
            found.append((distance, -count, candidate))
    if not found:
        return None
    found.sort()
    if len(found) > 1 and found[0][:2] == found[1][:2]:
        return None  # two equally good corrections: guessing could pick the wrong one
    return found[0][2]


def correct(text: str, vocab: Counter[str]) -> str:
    """`text` with shorthand expanded and misspelt words replaced by report words (unchanged when nothing applies)."""

    def fix(match: re.Match[str]) -> str:
        word = match.group(0)
        lower = word.lower()
        if lower in SHORTHAND:
            return SHORTHAND[lower]
        if len(lower) < 4 or lower in vocab or lower in COMMON or not lower.isalpha() or lower in english_words():
            return word
        return _best_match(lower, vocab) or word

    return WORD.sub(fix, text)


def has_unknown_words(text: str, vocab: Counter[str]) -> bool:
    """True when `text` has a word (3+ letters) that is not in the report, not English and not known shorthand:
    probably a typo or slang the spelling fix could not resolve."""
    for word in WORD.findall(text.lower()):
        if len(word) >= 3 and word.isalpha() and word not in vocab and word not in COMMON and word not in SHORTHAND:
            if word not in english_words():
                return True
    return False
