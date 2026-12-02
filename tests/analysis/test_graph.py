"""D7 (A6): the analysis flow, the saved analyses, the background jobs and the download sections (fake model)."""

from __future__ import annotations

import json
import re
import threading

import pytest

from app.agents.analysis import graph as graph_module
from app.agents.analysis.context import AnalysisContext
from app.agents.analysis.export import analysis_sections
from app.agents.analysis.graph import report_hash, run_analysis
from app.agents.analysis.input import load_report
from app.agents.analysis.jobs import AI_UNAVAILABLE, FAILED, AnalysisJobs
from app.agents.analysis.schema import Analysis
from app.agents.analysis.store import AnalysisStore, InvalidReportId
from app.agents.research.prompts import FIXED_TEXTS
from tests.analysis.fakes import FIXTURE_REPORTS, RuleModel, load_json

SECTION_PROMPT = "You judge the sentiment of ONE section"
SOURCE_PROMPT = "You judge how each source is used"
OVERALL_PROMPT = "You write ONE short reason"
RECS_PROMPT = "You turn a research report"


def smart_reply(prompt: str) -> str:
    """A fake AI that answers every analysis prompt sensibly, using only ids that appear in the prompt."""
    if prompt.startswith(SECTION_PROMPT):
        ids = sorted({int(n) for group in re.findall(r"\[(\d+(?:,\s*\d+)*)\]", prompt) for n in group.split(",")})
        return json.dumps(
            {"label": "positive", "confidence": 0.8, "justification": "Growth.", "evidence_source_ids": ids}
        )
    if prompt.startswith(SOURCE_PROMPT):
        ids = [int(n) for n in re.findall(r"^\[(\d+)\] \"", prompt, flags=re.M)]
        return json.dumps({"sources": [{"source_id": n, "label": "neutral", "justification": "Figures."} for n in ids]})
    if prompt.startswith(OVERALL_PROMPT):
        return json.dumps({"justification": "Most sections describe growth."})
    if prompt.startswith(RECS_PROMPT):
        sections = re.findall(r"^Section (s\d+) \"", prompt, flags=re.M)
        items = []
        for sid in sections:
            body = prompt.split(f"Section {sid} ", 1)[1].split("\n\nSection ", 1)[0]
            ids = sorted({int(n) for group in re.findall(r"\[(\d+(?:,\s*\d+)*)\]", body) for n in group.split(",")})
            items.append(
                {"kind": "takeaway", "text": f"Point from {sid}.", "section_ids": [sid], "source_ids": ids[:2]}
            )
        items.append(
            {"kind": "next_step", "text": "Follow up next year.", "section_ids": sections[:1], "source_ids": []}
        )
        return json.dumps({"recommendations": items})
    return "{}"


def run(name: str, model=None) -> tuple[Analysis, AnalysisContext, RuleModel]:
    model = model or RuleModel(rule=smart_reply)
    ctx = AnalysisContext(llm=model)
    return run_analysis(load_json(name), ctx=ctx), ctx, model


@pytest.mark.parametrize("path", FIXTURE_REPORTS, ids=lambda p: p.stem)
def test_a_full_run_on_every_fixture_gives_a_valid_linked_analysis(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    data = data.get("report", data)
    model = RuleModel(rule=smart_reply)
    ctx = AnalysisContext(llm=model)
    analysis = run_analysis(data, ctx=ctx)
    report = load_report(data)
    Analysis.model_validate_json(analysis.model_dump_json())  # round-trips
    section_ids = {s.section_id for s in report.sections}
    source_ids = {s.id for s in report.sources}
    assert [s.section_id for s in analysis.sections] == [
        s.section_id for s in sorted(report.sections, key=lambda s: s.index)
    ]
    assert [s.source_id for s in analysis.sources] == sorted(source_ids)
    assert analysis.overall.section_id == "overall"
    for rec in analysis.recommendations:
        assert set(rec.section_ids) <= section_ids and set(rec.source_ids) <= source_ids
    assert analysis.report_id == report.report_id and analysis.report_hash == report_hash(report)
    non_empty = sum(1 for s in report.sections if s.text.strip() not in FIXED_TEXTS)
    judged = any(s.label != "insufficient" for s in analysis.sections)
    # one call per section with content; sources and overall only when a section was judged; recommendations once
    assert ctx.requests == non_empty + 2 * judged + (1 if non_empty else 0)


def test_report_hash_is_the_documented_rule():
    report = load_report(load_json("synthetic-ev-2w"))
    assert report_hash(report) == "f60a566215b23b05f8b55e1bd38f4b502b77705af3241711db037e889c64f560"


def test_editing_a_section_changes_the_hash():
    data = load_json("synthetic-ev-2w")
    before = report_hash(load_report(data))
    data["sections"][0]["text"] += " One more sentence [1]."
    assert report_hash(load_report(data)) != before


def test_the_model_and_version_are_recorded():
    data = load_json("synthetic-ev-2w")
    analysis = run_analysis(data, llm=RuleModel(rule=smart_reply))
    assert analysis.report_version == data.get("version")
    assert analysis.model and analysis.created_at.endswith("+00:00")


def test_sections_run_in_parallel():
    seen, lock, both = [], threading.Lock(), threading.Event()

    def rule(prompt: str) -> str:
        if prompt.startswith(SECTION_PROMPT):
            with lock:
                seen.append(prompt)
                if len(seen) >= 2:
                    both.set()
            both.wait(timeout=2)  # two sections inside the AI at the same time
        return smart_reply(prompt)

    analysis, *_ = run("synthetic-ev-2w", RuleModel(rule=rule))
    assert both.is_set() and len(analysis.sections) == 5


def test_a_step_that_raises_still_gives_an_analysis_with_a_warning(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(graph_module, "source_sentiment", broken)
    monkeypatch.setattr(graph_module, "section_sentiment", broken)
    analysis, *_ = run("synthetic-ev-2w")
    assert analysis.sources == []
    assert {s.label for s in analysis.sections} == {"insufficient"}
    assert "The source step failed, so that part of the analysis is missing." in analysis.warnings
    assert "Section s1 could not be judged because of an error." in analysis.warnings
    assert analysis.overall.label == "insufficient"


def test_ai_down_gives_an_analysis_marked_unavailable():
    analysis, ctx, model = run("synthetic-ev-2w", RuleModel(rule=lambda p: ConnectionError("down")))
    assert ctx.unavailable and ctx.answered == 0
    assert {s.label for s in analysis.sections} == {"insufficient"}
    assert len(model.calls) <= 4  # the parallel section calls already on their way; nothing after them


def test_an_all_empty_report_needs_no_ai():
    data = load_json("research_no_info_section")
    for section in data["sections"]:
        section["text"] = "No reliable information found for this section."
    model = RuleModel(rule=smart_reply)
    analysis = run_analysis(data, llm=model)
    assert model.calls == []
    assert analysis.overall.label == "insufficient" and analysis.recommendations == []


# ---- the store ----


def test_the_store_saves_atomically_and_loads(tmp_path):
    store = AnalysisStore(tmp_path)
    analysis, *_ = run("synthetic-ev-2w")
    store.save(analysis)
    assert store.load("synthetic-ev-2w") == analysis
    assert [p.name for p in tmp_path.iterdir()] == ["synthetic-ev-2w.json"]  # no temporary file left
    assert store.delete("synthetic-ev-2w") and store.load("synthetic-ev-2w") is None


@pytest.mark.parametrize("bad", ["../secret", "a/b", "/etc/passwd", "", "x" * 200, "a.b", "..", "a b"])
def test_the_store_refuses_ids_that_are_not_plain_names(tmp_path, bad):
    with pytest.raises(InvalidReportId):
        AnalysisStore(tmp_path).load(bad)


def test_an_unreadable_file_is_ignored(tmp_path):
    (tmp_path / "r1.json").write_text("{broken", encoding="utf-8")
    assert AnalysisStore(tmp_path).load("r1") is None


# ---- background jobs ----


def jobs_with(tmp_path, model, background=False) -> AnalysisJobs:
    return AnalysisJobs(AnalysisStore(tmp_path), context=lambda: AnalysisContext(llm=model), background=background)


def test_a_finished_job_is_saved_and_leaves_no_state(tmp_path):
    jobs = jobs_with(tmp_path, RuleModel(rule=smart_reply))
    report = load_report(load_json("synthetic-ev-2w"))
    assert jobs.start(report)
    assert jobs.state(report.report_id) is None
    assert jobs.store.load(report.report_id).report_id == report.report_id


def test_a_second_start_while_running_is_refused(tmp_path):
    release = threading.Event()

    def slow(prompt: str) -> str:
        release.wait(timeout=5)
        return smart_reply(prompt)

    jobs = jobs_with(tmp_path, RuleModel(rule=slow), background=True)
    report = load_report(load_json("synthetic-ev-2w"))
    assert jobs.start(report)
    assert jobs.state(report.report_id).status == "running"
    assert not jobs.start(report)
    release.set()
    for _ in range(200):
        if jobs.state(report.report_id) is None:
            break
        threading.Event().wait(0.02)
    assert jobs.state(report.report_id) is None and jobs.store.load(report.report_id) is not None


def test_no_ai_at_all_fails_and_keeps_the_earlier_analysis(tmp_path):
    report = load_report(load_json("synthetic-ev-2w"))
    good = jobs_with(tmp_path, RuleModel(rule=smart_reply))
    good.start(report)
    before = good.store.load(report.report_id)
    down = jobs_with(tmp_path, RuleModel(rule=lambda p: ConnectionError("down")))
    down.start(report)
    assert down.state(report.report_id).status == "failed"
    assert down.state(report.report_id).message == AI_UNAVAILABLE
    assert down.store.load(report.report_id) == before


def test_an_unexpected_error_fails_with_a_plain_message(tmp_path):
    def broken(report, version, ctx):
        raise RuntimeError("secret detail")

    jobs = AnalysisJobs(AnalysisStore(tmp_path), runner=broken, background=False)
    report = load_report(load_json("synthetic-ev-2w"))
    jobs.start(report)
    assert jobs.state(report.report_id).message == FAILED
    assert jobs.start(report)  # a failed job can be started again


# ---- download sections (H5) ----


def test_download_sections_in_order_with_citations():
    analysis, *_ = run("synthetic-ev-2w")
    report = load_report(load_json("synthetic-ev-2w"))
    sections = analysis_sections(analysis, report)
    titles = [s.title for s in sections]
    assert titles == ["Overall sentiment", "Sentiment by section", "Takeaways", "Next steps"]
    assert [s.number for s in sections] == [1, 2, 3, 4]
    assert sections[0].paragraphs[0].startswith("Positive. Most sections describe growth. [")
    assert sections[1].paragraphs[0].startswith(f"{report.sections[0].title}: positive.")
    assert sections[3].paragraphs == ["Follow up next year."]
