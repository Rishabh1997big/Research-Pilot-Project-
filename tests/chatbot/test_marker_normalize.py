"""Models write citations in odd shapes (found with the real model: 【E1】). They are normalised before clean-up."""

from __future__ import annotations

import pytest

from app.chatbot.chat.claimcheck import normalize_markers, strip_invalid_citations


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Rust had 22 percent【E1】.", "Rust had 22 percent[E1]."),
        ("Both agree ［E1］［E2］.", "Both agree [E1][E2]."),
        ("Supported by [E1, E2].", "Supported by [E1][E2]."),
        ("Supported by [E1,E3] and [E2; E4].", "Supported by [E1][E3] and [E2][E4]."),
        ("Mixed [E1, 2, E3].", "Mixed [E1][E2][E3]."),
        ("Already fine [E1][E2].", "Already fine [E1][E2]."),
        ("No markers here, 3,000 units [1].", "No markers here, 3,000 units [1]."),
        ("", ""),
        ("Brackets [not a marker] stay.", "Brackets [not a marker] stay."),
    ],
)
def test_marker_variants_become_standard(raw: str, expected: str) -> None:
    assert normalize_markers(raw) == expected


def test_a_variant_citation_to_an_unsent_excerpt_is_still_removed() -> None:
    cleaned, removed = strip_invalid_citations("Fact one【E1】. Fact two【E9】.", excerpt_count=3)
    assert cleaned == "Fact one[E1]. Fact two." and removed == ["[E9]"]
    cleaned, removed = strip_invalid_citations("Fact [E1, E7].", excerpt_count=3)
    assert cleaned == "Fact [E1]." and removed == ["[E7]"]
