"""Phase 2: the same fact stated by two sections is kept once (nodes/dedupe.py)."""

from app.agents.research.nodes.dedupe import dedupe_sections
from app.agents.research.state import text_hash

FACT = "Two-wheelers account for more than 70% of all vehicles on Indian roads"


def section(sid: str, raw: str, status: str = "written") -> dict:
    return {"section_id": sid, "status": status, "raw_text": raw, "content_hash": text_hash(raw),
            "cited_source_ids": [], "warnings": []}  # fmt: skip


def state(sections: dict, to_verify=None) -> dict:
    return {
        "outline": [{"section_id": sid} for sid in sections],
        "sections": sections,
        "sections_to_verify": to_verify,
    }


def test_a_repeated_fact_is_removed_from_the_later_section_only():
    s1 = section("s1", f"{FACT} [S1]. Sales doubled in 2023 [S2].")
    s2 = section("s2", f"{FACT}, data show [S1]. Charging points numbered 8,400 [S3].")

    changed = dedupe_sections(state({"s1": s1, "s2": s2}))

    assert list(changed) == ["s2"]
    assert changed["s2"]["raw_text"] == "Charging points numbered 8,400 [S3]."
    assert changed["s2"]["content_hash"] == text_hash("Charging points numbered 8,400 [S3].")
    assert "repeated_facts_removed:1" in changed["s2"]["warnings"]


def test_different_numbers_are_different_facts():
    s1 = section("s1", "Electric scooter sales in Testland rose 38% in 2025 [S1].")
    s2 = section("s2", "Electric scooter sales in Testland rose 12% in 2025 [S2]. Other fact here [S3].")
    assert dedupe_sections(state({"s1": s1, "s2": s2})) == {}


def test_a_section_is_never_emptied():
    s1 = section("s1", f"{FACT} [S1].")
    s2 = section("s2", f"{FACT} [S2].")
    assert dedupe_sections(state({"s1": s1, "s2": s2})) == {}


def test_a_change_pass_only_edits_the_sections_it_rewrote():
    s1 = section("s1", f"Other fact one [S4]. {FACT} [S1].")
    s2 = section("s2", f"{FACT} [S1]. Charging points numbered 8,400 [S3].")

    # only s1 was changed: the repeat is removed from s1, never from the untouched s2
    changed = dedupe_sections(state({"s1": s1, "s2": s2}, to_verify=["s1"]))

    assert list(changed) == ["s1"] and changed["s1"]["raw_text"] == "Other fact one [S4]."
