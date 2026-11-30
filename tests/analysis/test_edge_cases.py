"""D8 (A7): edge cases, each through the full analysis flow with a fake model (no network, no keys)."""

from __future__ import annotations

import copy
import json

from app.agents.analysis.context import CAP_WARNING, AnalysisContext
from app.agents.analysis.graph import run_analysis
from app.agents.analysis.recommendations import NO_CONTENT_WARNING, SHORTENED_WARNING
from app.agents.analysis.sentiment import MAX_SECTION_CHARS, shorten
from tests.analysis.fakes import RuleModel, load_json
from tests.analysis.test_graph import SECTION_PROMPT, smart_reply

NO_INFO = "No reliable information found for this section."


def report(*sections: tuple[str, str], sources: int = 3) -> dict:
    return {
        "report_id": "edge",
        "title": "Edge report",
        "topic": "Edge cases",
        "sections": [
            {"section_id": f"s{n}", "index": n, "title": title, "text": text}
            for n, (title, text) in enumerate(sections, start=1)
        ],
        "sources": [
            {"id": n, "url": f"https://example.org/{n}", "title": f"Source {n}", "status": "verified"}
            for n in range(1, sources + 1)
        ],
    }


def analyse(data: dict, rule=smart_reply, **ctx_args):
    model = RuleModel(rule=rule)
    ctx = AnalysisContext(llm=model, **ctx_args)
    return run_analysis(data, ctx=ctx), ctx, model


GROWTH = "Sales of electric scooters grew by forty percent in the year to March, led by cheaper models [1]. " * 2


def test_a_one_section_report():
    analysis, ctx, _ = analyse(report(("Market", GROWTH)))
    assert [s.section_id for s in analysis.sections] == ["s1"]
    assert analysis.overall.label == "positive" and analysis.overall.evidence_source_ids == [1]
    assert [s.label for s in analysis.sources] == ["neutral", "insufficient", "insufficient"]  # 2 and 3 never cited
    assert ctx.requests == 4 and ctx.warnings == []


def test_conflicting_sources_make_a_mixed_section():
    data = load_json("synthetic-remote-work")  # its sources disagree on productivity

    def rule(prompt: str) -> str:
        if prompt.startswith(SECTION_PROMPT) and "[1]" in prompt and "[3]" in prompt:
            return json.dumps({"label": "mixed", "confidence": 0.7, "justification": "Sources disagree.",
                               "evidence_source_ids": [1, 3]})  # fmt: skip
        return smart_reply(prompt)

    analysis, *_ = analyse(data, rule)
    s2 = next(s for s in analysis.sections if s.section_id == "s2")
    assert (s2.label, s2.evidence_source_ids) == ("mixed", [1, 3])


def test_25_sources_keep_the_designed_number_of_calls():
    analysis, ctx, model = analyse(load_json("edge_25_sources"))
    sections = len(analysis.sections)
    assert len(analysis.sources) == 25
    assert (
        ctx.requests == len(model.calls) == sections + 3
    )  # sections + ONE for all sources + overall + recommendations


def test_a_very_long_section_is_cut_before_the_ai_with_a_warning():
    long_text = ("Battery prices kept falling as factories grew and new chemistries arrived [1]. " * 600).strip()
    assert len(long_text) > 3 * MAX_SECTION_CHARS
    analysis, ctx, model = analyse(report(("Long", long_text), ("Short", GROWTH)))
    section_prompts = [p for p in model.prompts() if p.startswith(SECTION_PROMPT)]
    assert max(len(p) for p in section_prompts) < MAX_SECTION_CHARS + 1500
    assert f"Section s1 is very long; only its first {MAX_SECTION_CHARS} characters were judged." in analysis.warnings
    assert SHORTENED_WARNING in analysis.warnings
    assert analysis.sections[0].label == "positive"
    assert all(len(p) < 25_000 for p in model.prompts())


def test_shorten_cuts_after_a_sentence_or_at_a_word():
    text = "One two three. Four five six. Seven eight nine."
    assert shorten(text, 100) == text
    assert shorten(text, 40) == "One two three. Four five six. ..."
    assert shorten(text, 30) == "One two three. Four five ..."
    assert shorten("a" * 50 + " " + "b" * 50, 60) == "a" * 50 + " ..."


def test_non_english_text_gives_a_normal_result():
    data = report(
        ("市場", "電動スクーターの販売は昨年40%増加した [1]。価格は下がり、充電設備も増えている [2]。" * 3),
        ("बाज़ार", "भारत में इलेक्ट्रिक स्कूटर की बिक्री तेज़ी से बढ़ी है [3]। सरकार ने सब्सिडी दी है [1]।" * 3),
        ("Mercado", "Las ventas de motos eléctricas crecieron un 40 % el año pasado [2]. " * 3),
    )
    analysis, ctx, _ = analyse(data)
    assert len(analysis.sections) == 3 and analysis.overall.label in {"positive", "neutral", "mixed", "insufficient"}
    assert analysis.model_dump_json()  # serialises without trouble


def test_only_empty_sections_need_no_ai_at_all():
    data = report(
        ("A", NO_INFO), ("B", "This section could not be written. Please try a change request for this section.")
    )
    analysis, ctx, model = analyse(data)
    assert model.calls == [] and ctx.requests == 0
    assert analysis.overall.label == "insufficient"
    assert analysis.recommendations == [] and NO_CONTENT_WARNING in analysis.warnings
    assert {s.label for s in analysis.sources} == {"insufficient"}


def test_the_call_cap_stops_cleanly_with_a_warning():
    analysis, ctx, model = analyse(load_json("synthetic-ev-2w"), max_requests=2)
    assert ctx.requests == 2 and len(model.calls) == 2
    assert CAP_WARNING in analysis.warnings
    assert analysis.overall.section_id == "overall"  # still a complete, valid analysis


def test_a_broken_marker_and_extra_keys_do_not_stop_the_analysis():
    data = copy.deepcopy(report(("Market", GROWTH + " See also [9].")))
    data["extra"] = {"anything": True}
    analysis, *_ = analyse(data)
    assert any("[9]" in w for w in analysis.warnings)
    assert all(9 not in s.evidence_source_ids for s in analysis.sections)


def test_a_capped_run_gives_only_the_cap_warning():
    analysis, *_ = analyse(load_json("synthetic-ev-2w"), max_requests=5)  # the sections only
    assert CAP_WARNING in analysis.warnings
    assert not any("not usable" in w for w in analysis.warnings)  # the AI was not asked; nothing was unusable
