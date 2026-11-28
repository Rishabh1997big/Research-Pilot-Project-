"""Reading a section's raw text back: paragraphs, sentences and their [S#] markers.

The writer (RA9) builds raw text from sentences joined by single spaces, each claim ending with its markers before the
final punctuation ("... 2025 [S1][S3]."), and paragraphs separated by a blank line. The compiler and the verifier
take it apart again with these helpers, so all three agree on the format.
"""

from __future__ import annotations

import re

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
