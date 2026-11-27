import copy
import json

import pytest

from app.agents.research.errors import ResearchError
from app.agents.research.export import to_report_json, validate_report_json
from app.agents.research.nodes.compile import compile_report
from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from app.agents.research.state import text_hash
from app.kb.schema import Report

NOW = "2026-12-01T10:00:00+00:00"


def source(n: int, domain: str = "", status: str = "fetched") -> dict:
    domain = domain or f"site{n}.org"
    return {"source_id": f"S{n}", "url": f"https://{domain}/page{n}", "title": f"Page {n}", "domain": domain,
            "fetched_at": "2026-11-30T09:00:00+00:00", "content_hash": f"h{n}", "status": status}  # fmt: skip


def section(section_id: str, raw_text: str, status: str = "written", **extra) -> dict:
    return {"section_id": section_id, "status": status, "raw_text": raw_text, "content_hash": text_hash(raw_text),
            "warnings": [], **extra}  # fmt: skip


def make_state(**extra) -> dict:
    outline = [
        {"section_id": sid, "title": title, "goal": "g", "subtopics": ["x"]}
        for sid, title in (("s1", "Market"), ("s2", "Players"), ("s3", "Outlook"))
    ]
    return {
        "run_id": "a1b2c3d4e5f6",
        "topic": "scooters",
        "clean_topic": "Electric scooters in Testland",
        "title": "Electric scooters in Testland",
        "outline": outline,
        "sections": {
            "s1": section("s1", "Sales rose to 412,000 [S5][S2]. Growth was 38% [S2].\n\nPrices fell [S3]."),
            "s2": section("s2", "Voltra leads [S3]. Zephyr follows [S5]."),
            "s3": section("s3", NO_INFO_TEXT, status="no_info"),
        },
        "sources": {f"S{n}": source(n) for n in range(1, 7)},
        "status": "completed",
        "version": 1,
        **extra,
    }


def test_markers_are_renumbered_by_first_appearance():
    report = compile_report(make_state(), config_default(), now=NOW)

    texts = [s["text"] for s in report["sections"]]
    assert texts[0] == "Sales rose to 412,000 [1][2]. Growth was 38% [2].\n\nPrices fell [3]."
    assert texts[1] == "Voltra leads [3]. Zephyr follows [1]."
    assert [(s["id"], s["url"]) for s in report["sources"]] == [
        (1, "https://site5.org/page5"),
        (2, "https://site2.org/page2"),
        (3, "https://site3.org/page3"),
    ]


def test_uncited_sources_are_omitted_and_fields_are_complete():
    report = compile_report(make_state(), config_default(), now=NOW)

    assert "https://site1.org/page1" not in json.dumps(report)
    assert report["sources"][0] == {
        "id": 1,
        "url": "https://site5.org/page5",
        "title": "Page 5",
        "domain": "site5.org",
        "accessed_at": "2026-11-30",
        "status": "unverified",
    }
    assert report["report_id"] == "a1b2c3d4e5f6" and report["updated_at"] == NOW
    assert [s["index"] for s in report["sections"]] == [1, 2, 3]


def test_an_unknown_marker_is_removed_with_a_warning_and_a_bare_sentence_is_dropped():
    state = make_state()
    state["sections"]["s2"] = section("s2", "Voltra leads [S3][S9]. A ghost claim [S9]. Zephyr follows [S5].")

    report = compile_report(state, config_default(), now=NOW)

    s2 = report["sections"][1]
    assert s2["text"] == "Voltra leads [3]. Zephyr follows [1]."
    assert "unknown_marker" in s2["warnings"]
    assert "section s2: a citation to an unknown source was removed" in report["warnings"]


def test_broken_sources_are_never_cited():
    state = make_state()
    state["sources"]["S3"]["status"] = "broken"

    report = compile_report(state, config_default(), now=NOW)

    assert all(s["status"] != "broken" for s in report["sources"])
    assert "Prices fell" not in report["sections"][0]["text"]  # its only source is broken
    assert report["sections"][1]["text"] == "Zephyr follows [1]."


@pytest.mark.parametrize(("status", "text"), [("no_info", NO_INFO_TEXT), ("failed", FAILED_TEXT),
                                              ("skipped", SKIPPED_TEXT)])  # fmt: skip
def test_fixed_texts_have_no_markers(status, text):
    state = make_state()
    state["sections"]["s3"] = section("s3", "anything [S1].", status=status)

    report = compile_report(state, config_default(), now=NOW)

    assert report["sections"][2]["text"] == text and "[" not in text


def test_a_section_that_was_never_researched_is_shown_as_skipped():
    state = make_state()
    del state["sections"]["s3"]

    assert compile_report(state, config_default(), now=NOW)["sections"][2]["text"] == SKIPPED_TEXT


def test_two_compiles_of_the_same_state_are_identical():
    assert compile_report(make_state(), config_default(), now=NOW) == compile_report(make_state(), config_default(),
                                                                                       now=NOW)  # fmt: skip


def test_renumbering_does_not_change_a_sections_content_hash():
    state = make_state()
    before = compile_report(state, config_default(), now=NOW)["sections"][1]
    state["sections"]["s1"] = section("s1", "New first claim [S6].")  # s2's display numbers change

    after = compile_report(state, config_default(), now=NOW)["sections"][1]

    assert before["text"] != after["text"]
    assert before["content_hash"] == after["content_hash"] == text_hash("Voltra leads [S3]. Zephyr follows [S5].")


def test_the_diversity_warning_triggers_when_one_site_dominates():
    state = make_state()
    for n in (2, 3, 5):
        state["sources"][f"S{n}"] = source(n, domain="big.org" if n != 5 else "small.org")

    report = compile_report(state, config_default(), now=NOW)

    assert "diversity: big.org supplies 67% of sources" in report["warnings"]


def test_the_validator_accepts_a_compiled_report_and_it_round_trips_as_json():
    report = to_report_json(make_state(), config_default(), now=NOW)

    assert validate_report_json(report) == []
    assert json.loads(json.dumps(report)) == report


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda r: r["sections"][0].update(text="Claim [9]."), "cites [9]"),
        (lambda r: r["sections"][0].update(text=" "), "empty text"),
        (lambda r: r["sources"].append({"id": 4, "url": "https://x.org", "title": "x", "status": "unverified"}),
         "never cited"),
        (lambda r: r["sections"][0].update(text="Claim [S1]."), "[S#] markers"),
        (lambda r: r["sources"][0].update(status="broken"), "broken"),
        (lambda r: r.update(report_id="bad id!"), "report_id"),
        (lambda r: r["sections"][1].update(section_id="s1"), "not unique"),
        (lambda r: r.update(sections=[]), "no sections"),
    ],
)  # fmt: skip
def test_the_validator_rejects_contract_breaks(change, problem):
    report = copy.deepcopy(compile_report(make_state(), config_default(), now=NOW))
    change(report)

    assert any(problem in p for p in validate_report_json(report)), validate_report_json(report)


def test_a_report_that_breaks_the_contract_is_never_shipped(monkeypatch):
    import app.agents.research.nodes.compile as compile_module

    monkeypatch.setattr(compile_module, "compile_report", lambda *a, **k: {"report_id": "", "sections": []})

    with pytest.raises(ResearchError) as caught:
        to_report_json(make_state(), config_default())
    assert caught.value.code == "E_INTERNAL"


def test_the_report_validates_as_the_chatbots_report_model():
    report = to_report_json(make_state(), config_default(), now=NOW)

    model = Report.model_validate(report)

    assert [s.section_id for s in model.sections] == ["s1", "s2", "s3"] and model.sources[0].id == 1


def config_default():
    from app.agents.research.config import ResearchConfig

    return ResearchConfig(_env_file=None)
