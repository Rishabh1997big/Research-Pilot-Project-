"""Reading a section's raw text back: paragraphs, sentences and their [S#] markers.

The writer (RA9) builds raw text from sentences joined by single spaces, each claim ending with its markers before the
final punctuation ("... 2025 [S1][S3]."), and paragraphs separated by a blank line. The compiler and the verifier
take it apart again with these helpers, so all three agree on the format.
"""

from __future__ import annotations

import re
from collections.abc import Collection

S_MARKERS = re.compile(r"(?:\s*\[S\d+\])+")
S_ID = re.compile(r"\[(S\d+)\]")
N_MARKERS = re.compile(r"\[(\d+)\]")
# A break after ".", "!" or "?", and after a marker followed by a space: in raw text markers always come right before
# the final punctuation, except after a shortened quote ("... [S1] Next" -> "... [S1]", "Next").
# Never right before a "[": the markers belong to the text before them.
SENTENCE_BREAK = re.compile(r"(?<=[.!?\]])\s+(?=[^\s\[])")
# Footnote markers copied from web pages ("[12]", "[citation needed]"). They are not our citations: a bare "[12]"
# would pass the contract check as report source 12, or break it. Removed wherever page text meets the model.
FOOTNOTE = re.compile(r"\s*\[(?:\d{1,4}|citation needed|note \d{1,4})\]", re.IGNORECASE)

# The writer model's own working notes, sometimes left inside a sentence's text (seen in real reports, 30 Nov 2026):
# '(source_ids: ["P25","P26"])', '(source_ids: ["P24"], "is_claim": true)', '【P8】', 'according to S15', a dangling
# "[" that became "[ [3]". They are not citations (the sentence's real sources travel separately) and never reach a
# report: strip_working_notes removes them. Ids are passage (P#) or source (S#) ids, 1 to 3 digits.
#
# Real text looks like ids too: a product "(P38)", a car "S500", code "f()", an empty list "[]". So:
# - notes no real sentence contains ("source_ids: [...]", "is_claim", "【...】") are always removed;
# - notes made only of ids ("[P8]", "(S15)", "according to S15") are removed only when every id in them is one the
#   model was given for this section (`known_ids`); any other P#/S# is ordinary text and stays;
# - brackets are removed only when a removed note left them empty, so "f()" and "[]" stay.
_ID = r"[PS]\d{1,3}"
_ALWAYS_NOTES = (
    re.compile(r'\s*\(\s*"?(?:source_ids|is_claim)"?\s*:?[^()]*\)\)?', re.IGNORECASE),  # (source_ids: [...], ...)
    re.compile(r'\s*"?(?:source_ids|is_claim)"?\s*:?\s*(?:\[[^\]]*\]|true|false)', re.IGNORECASE),  # without brackets
    re.compile(r"\s*【[^】]{0,40}】"),  # gpt-oss citation marks
)
_ID_NOTES = (
    re.compile(rf"\s*\[\s*{_ID}(?:\s*,\s*{_ID})*\s*\]"),  # [P8], [S1, P3]
    re.compile(rf"\s*\(\s*(?:source\s+)?{_ID}(?:\s*,\s*{_ID})*\s*\)", re.IGNORECASE),  # (S15), (source P8)
    re.compile(  # ", according to S15", ", a risk highlighted in S15", ", as reported in S9"
        rf"\s*,?\s*(?:\b(?:a|an|the)\s+\w+\s+)?\b(?:according\s+to|(?:as\s+)?(?:noted|reported|described|"
        rf"highlighted|emphasi[sz]ed|stated|mentioned|shown|cited|explained|observed|outlined)\s+(?:in|by))\s+{_ID}\b",
        re.IGNORECASE,
    ),
)
_IDS_IN = re.compile(rf"\b{_ID}\b", re.IGNORECASE)
_REMOVED = "\x00"  # marks where a note was, so only brackets a note emptied are removed
_LEFTOVER = rf"[\s{_REMOVED},;]*{_REMOVED}[\s{_REMOVED},;]*"  # only removed notes, spaces and separators
_EMPTIED_BRACKETS = re.compile(rf"\s*(?:\[{_LEFTOVER}\]|\({_LEFTOVER}\))")
_DANGLING_BRACKET = re.compile(r"\s*[\[(]\s*$")  # a sentence never ends with "[" or "("
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([.,;:!?])")


def strip_working_notes(text: str, known_ids: Collection[str] = ()) -> str:
    """`text` without the writer model's working notes (see above). `known_ids` are the passage and source ids the
    model was given for this section; a P#/S# that is not one of them is ordinary text and stays. Ordinary text,
    numbers, footnotes and the report's [n] citations are left alone, and a sentence without notes comes back
    unchanged. Used on a sentence's text BEFORE the writer adds its [S#] markers."""
    known = {i.upper() for i in known_ids}

    def only_known_ids(match: re.Match[str]) -> str:
        ids = _IDS_IN.findall(match.group(0))
        return _REMOVED if ids and all(i.upper() in known for i in ids) else match.group(0)

    cleaned = text
    for pattern in _ALWAYS_NOTES:
        cleaned = pattern.sub(_REMOVED, cleaned)
    for pattern in _ID_NOTES:
        cleaned = pattern.sub(only_known_ids, cleaned)
    cleaned = _DANGLING_BRACKET.sub(_REMOVED, cleaned)
    if cleaned == text:
        return text
    cleaned = _EMPTIED_BRACKETS.sub("", cleaned).replace(_REMOVED, " ")
    return _SPACE_BEFORE_PUNCT.sub(r"\1", " ".join(cleaned.split())).strip()


def paragraphs(raw_text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", raw_text) if p.strip()]


def sentences(paragraph: str) -> list[str]:
    """Sentences of a paragraph. A break is a ".", "!" or "?" followed by a space ("[S1]. Next")."""
    return [s for s in SENTENCE_BREAK.split(paragraph.strip()) if s]


def strip_footnotes(text: str) -> str:
    """The text without web footnote markers: "Sales were 5 units[12] in 2024." -> "Sales were 5 units in 2024." """
    return FOOTNOTE.sub("", text)


def source_ids(sentence: str) -> list[str]:
    return list(dict.fromkeys(S_ID.findall(sentence)))


def strip_markers(sentence: str) -> str:
    """The sentence without its [S#] markers: "Sales rose [S1][S2]." -> "Sales rose." """
    return S_MARKERS.sub("", sentence).strip()


def join(paragraph_sentences: list[list[str]]) -> str:
    return "\n\n".join(" ".join(s) for s in paragraph_sentences if s)


def with_markers(sentence: str, ids: list[str]) -> str:
    """The sentence with its markers replaced by `ids` (sorted by number); no markers when ids is empty."""
    text = strip_markers(sentence)
    if not ids:
        return text
    markers = "".join(f"[{i}]" for i in sorted(dict.fromkeys(ids), key=lambda s: int(s[1:])))
    if text.endswith("..."):
        return f"{text} {markers}"
    if text.endswith((".", "!", "?")):
        return f"{text[:-1].rstrip()} {markers}{text[-1]}"
    return f"{text} {markers}"
