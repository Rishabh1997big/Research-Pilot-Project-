"""D2 (A1): reading a report into plain sections, on every fixture report and on small hand-made reports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agents.analysis.input import (
    SectionView,
    citation_warnings,
    load_report,
    plain_text,
    section_views,
    sentences_citing,
    split_sentences,
)
from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from app.chatbot.kb.schema import ReportValidationError, cited_source_ids

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = [ROOT / "eval/fixtures/reports", ROOT / "eval/fixtures/real_reports", ROOT / "contracts/samples"]
REPORT_FILES = sorted(path for folder in FOLDERS for path in folder.glob("*.json"))
IDS = [path.stem for path in REPORT_FILES]

# Known empty sections (a fixed text) in reports that exist today. New reports in the folders are tested by the rules
# below without being listed here, so adding a report never breaks these tests.
KNOWN_EMPTY = {
    "research_no_info_section": {"s2"},
    "sample_report": {"s1"},
    "synthetic-remote-work": {"s5"},
}


def raw(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def load(path: Path):
    return load_report(json.loads(path.read_text(encoding="utf-8")))


def report(*texts: str, sources: int = 5, **extra) -> dict:
    return {
        "report_id": "r1",
        "title": "A report",
        "sections": [
            {"section_id": f"s{i}", "index": i, "title": f"Part {i}", "text": text} for i, text in enumerate(texts, 1)
        ],
        "sources": [
            {"id": n, "url": f"https://example.com/{n}", "title": f"Source {n}"} for n in range(1, sources + 1)
        ],
    } | extra


def test_every_folder_has_reports():
    for folder in FOLDERS:
        assert list(folder.glob("*.json")), f"no reports in {folder}"


@pytest.mark.parametrize("path", REPORT_FILES, ids=IDS)
def test_section_counts_and_order(path):
    rep = load(path)
    views = section_views(rep)
    assert len(views) == len(raw(path)["sections"])
    assert all(isinstance(v, SectionView) for v in views)
    assert [v.index for v in views] == sorted(s.index for s in rep.sections)
    for view in views:
        section = rep.section(view.section_id)
        assert (view.title, view.text) == (section.title, section.text)


@pytest.mark.parametrize("path", REPORT_FILES, ids=IDS)
def test_is_empty_exactly_for_fixed_text_sections(path):
    fixed = {NO_INFO_TEXT, FAILED_TEXT, SKIPPED_TEXT}
    expected = {s["section_id"] for s in raw(path)["sections"] if s["text"].strip() in fixed}
    assert {v.section_id for v in section_views(load(path)) if v.is_empty} == expected


@pytest.mark.parametrize("name, empty", sorted(KNOWN_EMPTY.items()))
def test_known_empty_sections(name, empty):
    path = next(p for p in REPORT_FILES if p.stem == name)
    views = section_views(load(path))
    assert {v.section_id for v in views if v.is_empty} == empty
    assert len(views) > len(empty)  # the other sections are not empty


@pytest.mark.parametrize("path", REPORT_FILES, ids=IDS)
def test_no_marker_left_in_text_plain(path):
    for view in section_views(load(path)):
        assert cited_source_ids(view.text_plain) == []
        assert "  " not in view.text_plain
        assert " ." not in view.text_plain and " ," not in view.text_plain
        assert view.word_count == len(view.text_plain.split()) > 0


@pytest.mark.parametrize("path", REPORT_FILES, ids=IDS)
def test_every_cited_id_is_a_real_source(path):
    rep = load(path)
    source_ids = {s.id for s in rep.sources}
    for view in section_views(rep):
        assert set(view.cited_source_ids) <= source_ids
        assert view.cited_source_ids == [n for n in cited_source_ids(view.text) if n in source_ids]
        if view.is_empty:
            assert view.cited_source_ids == []
    assert citation_warnings(rep) == []
    for source_id, pairs in sentences_citing(rep).items():
        assert source_id in source_ids
        for section_id, sentence in pairs:
            assert source_id in cited_source_ids(sentence)
            assert sentence in rep.section(section_id).text


@pytest.mark.parametrize("path", REPORT_FILES, ids=IDS)
def test_every_citation_is_found_in_some_sentence(path):
    """Splitting into sentences loses no citation: each (section, source) pair cited in the text has a sentence."""
    rep = load(path)
    pairs = {(sid, n) for n, items in sentences_citing(rep).items() for sid, _ in items}
    expected = {(v.section_id, n) for v in section_views(rep) for n in v.cited_source_ids}
    assert pairs == expected


def test_three_citation_forms_on_fixtures():
    ev = {v.section_id: v for v in section_views(load(ROOT / "eval/fixtures/reports/synthetic-ev-2w.json"))}
    assert "[2, 3]" in ev["s1"].text and ev["s1"].cited_source_ids == [1, 2, 3]  # list form
    assert "[1][4]" in ev["s2"].text and ev["s2"].cited_source_ids == [1, 4]  # adjacent form
    assert ev["s4"].cited_source_ids == [5, 4]  # single form, order of first appearance
    cited = sentences_citing(load(ROOT / "eval/fixtures/reports/synthetic-ev-2w.json"))
    assert ("s1", "The national target is 30 percent by 2030 [2, 3].") in cited[2]
    assert ("s1", "The national target is 30 percent by 2030 [2, 3].") in cited[3]
    assert ("s2", "Kestrel EV was second with 19 percent [1][4].") in cited[1]
    assert ("s2", "Kestrel EV was second with 19 percent [1][4].") in cited[4]


def test_three_citation_forms_in_one_section():
    views = section_views(load_report(report("Alpha rose [3]. Beta fell [2, 5]. Gamma held [1][4].")))
    assert views[0].cited_source_ids == [3, 2, 5, 1, 4]
    assert views[0].text_plain == "Alpha rose. Beta fell. Gamma held."
    cited = sentences_citing(load_report(report("Alpha rose [3]. Beta fell [2, 5]. Gamma held [1][4].")))
    assert cited == {
        1: [("s1", "Gamma held [1][4].")],
        2: [("s1", "Beta fell [2, 5].")],
        3: [("s1", "Alpha rose [3].")],
        4: [("s1", "Gamma held [1][4].")],
        5: [("s1", "Beta fell [2, 5].")],
    }


def test_source_cited_in_two_sections_appears_under_both():
    cited = sentences_citing(load(ROOT / "eval/fixtures/reports/synthetic-ev-2w.json"))
    assert {sid for sid, _ in cited[2]} == {"s1", "s3", "s5"}
    assert [sid for sid, _ in cited[1]] == ["s1", "s1", "s2", "s2"]  # report order, two sentences in each
    small = sentences_citing(load_report(report("Prices rose [1].", "Sales fell [1][2].")))
    assert small[1] == [("s1", "Prices rose [1]."), ("s2", "Sales fell [1][2].")]


def test_uncited_source_maps_to_an_empty_list():
    assert sentences_citing(load_report(report("Only one claim [2].", sources=3))) == {
        1: [],
        2: [("s1", "Only one claim [2].")],
        3: [],
    }


@pytest.mark.parametrize("fixed", [NO_INFO_TEXT, FAILED_TEXT, SKIPPED_TEXT])
def test_each_fixed_text_is_empty(fixed):
    views = section_views(load_report(report("Sales rose [1].", f"  {fixed}\n")))
    assert [v.is_empty for v in views] == [False, True]
    assert views[1].cited_source_ids == []
    assert sentences_citing(load_report(report("Sales rose [1].", fixed)))[1] == [("s1", "Sales rose [1].")]


def test_text_close_to_a_fixed_text_is_not_empty():
    views = section_views(load_report(report(f"{NO_INFO_TEXT} But one study exists [1].")))
    assert views[0].is_empty is False
    assert views[0].cited_source_ids == [1]


def test_unknown_marker_gives_a_warning_and_is_never_passed_on():
    rep = load_report(report("Real claim [1]. Invented claim [9]. Both [1, 7].", "Clean [2].", sources=2))
    views = section_views(rep)
    assert views[0].cited_source_ids == [1]
    assert 9 not in sentences_citing(rep) and 7 not in sentences_citing(rep)
    assert sentences_citing(rep)[1] == [("s1", "Real claim [1]."), ("s1", "Both [1, 7].")]
    assert citation_warnings(rep) == [
        "Section s1 cites [9], [7], but the report has no such source; ignored.",
    ]


def test_extra_report_keys_are_ignored():
    data = report("Sales rose [1].", version=3, warnings=["x"], metrics={"llm_calls": 4}, something_new={"a": 1})
    data["sections"][0]["future_field"] = True
    data["sources"][0]["status"] = "verified"
    data["sources"][0]["publisher"] = "unknown key"
    views = section_views(load_report(data))
    assert views[0].cited_source_ids == [1]


def test_invalid_report_raises_the_chatbot_validation_error():
    with pytest.raises(ReportValidationError):
        load_report({"report_id": "r1", "title": "", "sections": []})
    with pytest.raises(ReportValidationError):
        load_report(report("x", sources=0) | {"sections": "not a list"})


def test_sections_are_returned_in_index_order():
    data = report("First [1].", "Second [2].")
    data["sections"].reverse()
    assert [v.section_id for v in section_views(load_report(data))] == ["s1", "s2"]


@pytest.mark.parametrize(
    "text, plain",
    [
        ("Sales rose 44 percent [1].", "Sales rose 44 percent."),
        ("A [1], B [2, 3]; C [1][4]: D [5]!", "A, B; C: D!"),
        ("Two  spaces\tand tab [1] here.", "Two spaces and tab here."),
        ("Para one [1].\n\n\n\nPara two [2].", "Para one.\n\nPara two."),
        ("- item one [1]\n- item two [2]", "- item one\n- item two"),
        ("Keep [S1] and [ 5 ] and [a] as text.", "Keep [S1] and [ 5 ] and [a] as text."),
        ("Growth was 6.1 percent [2].", "Growth was 6.1 percent."),
    ],
)
def test_plain_text(text, plain):
    assert plain_text(text) == plain


@pytest.mark.parametrize(
    "text, sentences",
    [
        ("One [1]. Two [2]. Three.", ["One [1].", "Two [2].", "Three."]),
        ("Grew 6.1 percent [1]. In the U.S. market it fell.", ["Grew 6.1 percent [1].", "In the U.S. market it fell."]),
        ("Big growth... [1] The next one [2].", ["Big growth... [1]", "The next one [2]."]),
        ("Ends here. [1][2] Next starts.", ["Ends here. [1][2]", "Next starts."]),
        ("Line one [1]\n\nLine two [2]", ["Line one [1]", "Line two [2]"]),
        ("Is it? Yes! Sure [3].", ["Is it?", "Yes!", "Sure [3]."]),
    ],
)
def test_split_sentences(text, sentences):
    assert split_sentences(text) == sentences


# Review fixes: abbreviations, markers at the start of a line, markers in parentheses, one shared pattern.


@pytest.mark.parametrize(
    "text, sentences",
    [
        ("Dr. Smith said prices rose [2].", ["Dr. Smith said prices rose [2]."]),
        ("The U.S. Senate agreed [3].", ["The U.S. Senate agreed [3]."]),
        ("The U.K. and the E.U. agreed [1]. Talks end [2].", ["The U.K. and the E.U. agreed [1].", "Talks end [2]."]),
        ("J. Smith and Mr. Lee wrote it [1]. It sold [2].", ["J. Smith and Mr. Lee wrote it [1].", "It sold [2]."]),
        ("Costs fell, e.g. Delhi [1]. Prices rose [2].", ["Costs fell, e.g. Delhi [1].", "Prices rose [2]."]),
        ("See Fig. 3 for details [1]. It fell.", ["See Fig. 3 for details [1].", "It fell."]),
        ("Acme Inc. Grew fast [1].", ["Acme Inc. Grew fast [1]."]),
        ("Sales rose in 2025. Prices fell [1].", ["Sales rose in 2025.", "Prices fell [1]."]),
    ],
)
def test_abbreviations_and_initials_do_not_end_a_sentence(text, sentences):
    assert split_sentences(text) == sentences


def test_marker_at_the_start_of_a_line_stays_on_its_line():
    assert split_sentences("Sales rose.\n[2] A note on method.") == ["Sales rose.", "[2] A note on method."]
    cited = sentences_citing(load_report(report("Sales rose.\n[2] A note on method.")))
    assert cited[2] == [("s1", "[2] A note on method.")]  # never credited to "Sales rose."
    assert split_sentences("Sales rose.\n\n[1][2] Method note. More [3].") == [
        "Sales rose.",
        "[1][2] Method note.",
        "More [3].",
    ]


def test_marker_after_a_full_stop_on_the_same_line_still_joins_its_sentence():
    assert split_sentences("Sales rose. [1] Prices fell [2].") == ["Sales rose. [1]", "Prices fell [2]."]


@pytest.mark.parametrize(
    "text, plain",
    [
        ("Sales rose sharply ([1]).", "Sales rose sharply."),
        ("Sales rose ( [1][2] ) last year.", "Sales rose last year."),
        ("Sales rose ([1, 2], [3]).", "Sales rose."),
        ("Sales rose (see [3]).", "Sales rose (see)."),
        ("Call f() here [1].", "Call f() here."),
    ],
)
def test_markers_in_parentheses_leave_no_empty_brackets(text, plain):
    assert plain_text(text) == plain


def test_marker_pattern_is_the_chatbots_own():
    from app.agents.analysis import input as analysis_input
    from app.chatbot.kb import schema

    assert analysis_input.MARKER is schema._MARKER
