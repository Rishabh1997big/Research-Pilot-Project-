"""E8: the judge sample (fixed seed, every kind) and the agreement maths (no network, no keys)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import judge_sample as js  # noqa: E402

from eval.metrics.citations import PageText  # noqa: E402


def detail(topic: str, n: int) -> dict:
    citations = [{"section_id": "s1", "sentence": f"{topic} sentence {i}.", "source_id": 1, "url": "https://a.example",
                  "verdict": "yes", "reason": "ok"} for i in range(n)]  # fmt: skip
    claims = [{"section_id": "s2", "claim": f"{topic} claim {i}.", "pages_used": [1], "verdict": "supported",
               "reason": "ok"} for i in range(n)]  # fmt: skip
    return {
        "topic_id": topic,
        "report": {"sources": [{"id": 1, "url": "https://a.example"}]},
        "citations": {"citations": citations + [{"section_id": "s1", "sentence": "x", "source_id": 1,
                                                 "url": "https://a.example", "verdict": None, "reason": ""}]},
        "grounding": {"claims": claims},
        "coverage": {"score": 0.5, "covered": ["aspect a"], "missing": ["aspect b"], "evidence": {"aspect a": "q"}},
        "structure": {"scores": {"clarity": 4, "logical_order": 3}, "reasons": {"clarity": "c", "logical_order": "l"}},
    }  # fmt: skip


def write_run(tmp_path: Path) -> Path:
    folder = tmp_path / "run1"
    folder.mkdir()
    for i, topic in enumerate(("t01", "t02", "t03")):
        (folder / f"{topic}.json").write_text(json.dumps(detail(topic, 3 + i)), encoding="utf-8")
    return tmp_path


def test_decisions_leave_out_unjudged_items(tmp_path):
    items = js.decisions("run1", write_run(tmp_path))

    kinds = [i["kind"] for i in items]
    assert kinds.count("citation_support") == 3 + 4 + 5  # the unjudged citation (verdict None) is left out
    assert kinds.count("coverage") == 6 and kinds.count("structure") == 6


def test_the_same_seed_gives_the_same_sample(tmp_path):
    items = js.decisions("run1", write_run(tmp_path))

    assert js.sample(items, seed=7) == js.sample(items, seed=7)
    assert js.sample(items, seed=7) != js.sample(items, seed=8)


def test_the_sample_covers_every_kind(tmp_path):
    chosen = js.sample(js.decisions("run1", write_run(tmp_path)), seed=1)

    assert len(chosen) == 20
    assert {i["kind"] for i in chosen} == set(js.KINDS)
    assert all(sum(i["kind"] == k for i in chosen) >= 5 for k in js.KINDS)


def test_a_short_kind_is_topped_up_from_the_others():
    items = [{"kind": "citation_support", "topic": "t01", "n": i} for i in range(30)]
    items += [{"kind": "structure", "topic": "t01", "n": 100 + i} for i in range(2)]
    chosen = js.sample(items, seed=3)

    assert len(chosen) == 20 and sum(i["kind"] == "structure" for i in chosen) == 2


def test_negative_decisions_are_the_ones_where_the_judge_found_a_problem():
    assert js.is_negative({"kind": "citation_support", "answer": "partial"})
    assert js.is_negative({"kind": "claim_support", "answer": "unsupported"})
    assert js.is_negative({"kind": "coverage", "answer": "not covered"})
    assert js.is_negative({"kind": "structure", "answer": "3"})
    assert not js.is_negative({"kind": "citation_support", "answer": "yes"})
    assert not js.is_negative({"kind": "structure", "answer": "4"})


def test_coverage_rows_show_where_the_evidence_is_in_the_report():
    report = {"sections": [{"section_id": "s2", "text": "In FY2026, TVS led with 341,513 units [1]."}]}
    found = js.coverage_context({"aspect": "key manufacturers", "reason": "In FY2026, TVS led with 341,513 units",
                                 "report": report})  # fmt: skip
    missing = js.coverage_context({"aspect": "battery recycling plants", "reason": "", "report": report})

    assert "in s2:" in found
    assert "No report sentence shares two or more words" in missing


def test_agreement_maths():
    rows = [("citation_support", "yes", "yes"), ("citation_support", "yes", "partial"),
            ("claim_support", "supported", "Supported"), ("coverage", "covered", "not covered"),
            ("structure", "4", "3"), ("structure", "4", "2")]  # fmt: skip
    result = js.agreement(rows)

    assert result["checked"] == 6 and result["overall"] == round(3 / 6, 3)
    assert result["per_kind"] == {"citation_support": 0.5, "claim_support": 1.0, "coverage": 0.0, "structure": 0.5}


def test_the_file_round_trip_and_scoring(tmp_path):
    items = js.decisions("run1", write_run(tmp_path))
    chosen = js.sample(items, seed=1)
    text = js.HEADER + js.render_round("run1", 1, 1, chosen, page_text=lambda url: PageText("page", "research_cache"))
    assert "Checked by:" in text and "not finished until a team member" in text

    lines = text.splitlines()
    first_row = next(i for i, line in enumerate(lines) if line.startswith("| 1 |"))
    kind, judge = lines[first_row].split(" | ")[1:3]
    lines[first_row] = f"| 1 | {kind} | {judge} | {judge} | read it |  |"
    rounds = js.read_rounds("\n".join(lines))
    assert rounds == [[(kind, judge, judge)]]  # only the filled-in row counts
    assert js.agreement(rounds[0])["overall"] == 1.0


def test_the_judge_input_shows_the_exact_excerpt():
    item = {"kind": "citation_support", "topic": "t01", "section": "s1", "sentence": "Sales rose.", "sources": [1],
            "urls": ["https://a.example"], "answer": "yes", "reason": "ok"}  # fmt: skip
    shown = js.judge_input(item, page_text=lambda url: PageText("Sales rose in 2025.", "research_cache"))

    assert "Sales rose." in shown and "[1] Sales rose in 2025." in shown
