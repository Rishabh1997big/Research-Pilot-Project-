"""Integration finding 1: a failed or thinned section must say WHY its claims were dropped."""

from app.agents.research.nodes.compile import compile_report
from app.agents.research.nodes.writer import write_section
from tests.research.fakes import FakeLLM
from tests.research.replies import sentence, written
from tests.research.test_compile import NOW, config_default, make_state
from tests.research.test_compile import section as state_section
from tests.research.test_writer import ITEM, STATE, section


def test_the_reasons_for_dropped_claims_are_recorded(make_deps_for):
    output = written(
        [
            sentence("Sales reached 999,999 units in 2025.", "S1"),  # a number that is not in the source
            sentence("Voltra is the most loved brand.", "S7"),  # only an unknown source id
            sentence("Zephyr Mobility sold 96,000 units.", "S2"),
            sentence("Zephyr Mobility sold 96,000 units.", "S2"),  # a repeat
        ]
    )

    result, stats = write_section(STATE, section(), ITEM, make_deps_for(FakeLLM(replies=[output, output])))

    assert stats.dropped == {"number_mismatch": 1, "no_source": 1, "duplicate": 1}
    assert "dropped_claims:3" in result.warnings, "the existing warning is unchanged"
    assert "drop_reasons:duplicate=1,no_source=1,number_mismatch=1" in result.warnings


def test_drop_reasons_stay_in_the_section_but_out_of_the_report_warnings():
    state = make_state()
    state["sections"]["s1"] = state_section(
        "s1", "Sales rose [S5].", warnings=["dropped_claims:3", "drop_reasons:no_source=3", "weak_support"]
    )

    report = compile_report(state, config_default(), now=NOW)

    assert "drop_reasons:no_source=3" in report["sections"][0]["warnings"]
    assert not any("drop reasons" in w or "drop_reasons" in w for w in report["warnings"])
    assert any("s1" in w for w in report["warnings"]), "the other warning of that section is still reported"


def test_non_breaking_hyphens_become_plain_hyphens(make_deps_for):
    output = written(
        [
            sentence("Sales grew 38% in 2025 \u2013 a record year.", "S1"),
            sentence("Zephyr Mobility sold 96,000 units for a long\u2011term high.", "S2"),
            sentence("The subsidy of 12,000 testmarks runs until March 2027.", "S4"),
        ]
    )

    result, _ = write_section(STATE, section(), ITEM, make_deps_for(FakeLLM(replies=[output])))

    assert "\u2011" not in result.raw_text and "long-term high" in result.raw_text
    assert "\u2013" in result.raw_text, "an en dash is real punctuation and stays"
