"""E7 (B5, B4): the evaluation runner and the run comparison, with every step faked (no AI, no network, no keys)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from eval.chatbot_runner import Question
from eval.config import version_config
from eval.fake_models import PlumbingJudge
from eval.judge import JudgeLimitReached
from eval.results import load_run
from eval.run_eval import Research, Tools, run
from tests.eval.fakes import RuleModel
from tests.eval.helpers import judge, pages, report

ROOT = Path(__file__).resolve().parents[2]
TOPICS = [("t01", "EVs"), ("t02", "Batteries"), ("t03", "Payments")]
PAGES = {1: "Sales rose 40%. Ola leads.", 2: "Sales up 40% in 2025.", 3: "FAME ended in March."}


def answered(report_data, questions):
    rows = []
    for q in questions:
        rows.append({
            "id": q.id, "type": q.type, "question": q.question, "answer": "Sales rose 40% [1].",
            "refused": q.must_refuse, "source_sections": ["s1"], "contexts": ["Sales rose 40% in 2025."], "hit": True,
            "facts_in_context": None, "facts_in_answer": None, "latency_ms": 12.0, "must_refuse": q.must_refuse,
            "error": None, "sources": [], "expect_no_search": False, "searched": True,
        })  # fmt: skip
    return rows


def questions(topic_id):
    answerable = Question(id=f"{topic_id}-a", type="answerable", question="How fast did sales grow?",
                          expected_sections=("s1",))  # fmt: skip
    refuse = Question(id=f"{topic_id}-r", type="must_refuse", question="What colour is it?", must_refuse=True)
    return [answerable, refuse], {f"{topic_id}-a": "Sales rose 40% in 2025.", f"{topic_id}-r": None}


METRICS = {"llm_calls": 17, "latency_s": 50.0, "input_tokens": 1000, "output_tokens": 500, "searches": 9, "fetches": 20}


def tools(tmp_path, research=None, model=None, **kwargs) -> Tools:
    def frozen(topic_id, topic, version):
        return Research(report() | {"report_id": f"r-{topic_id}"}, "completed", dict(METRICS))

    return Tools(
        research=research or frozen, judge=judge(model or PlumbingJudge(), tmp_path), pages=pages(tmp_path, PAGES),
        check=lambda url: "ok", ask=answered, aspects={"t01": ["sales"]}, questions=questions, **kwargs,
    )  # fmt: skip


def test_a_run_scores_every_topic_and_saves_it(tmp_path):
    result, stopped = run("v2-test", "v2", TOPICS, tools(tmp_path), directory=tmp_path, config={"x": 1})
    assert stopped is None and [t.status for t in result.topics] == ["done"] * 3
    saved = load_run("v2-test", tmp_path)
    first = saved.topics[0]
    assert first.report_metrics["citation_validity"] is not None and first.report_metrics["structure"] == 4.0
    assert first.chatbot_metrics["refusal_recall"] == 1.0 and first.chatbot_metrics["wrong_refusal_rate"] == 0.0
    assert first.chatbot_metrics["faithfulness"] == 1.0 and first.chatbot_metrics["context_recall"] == 1.0
    assert first.system_metrics["llm_calls"] == 17 and first.system_metrics["chat_p50_ms"] == 12.0
    assert first.system_metrics["research_cost_usd"] is None
    assert "system_metrics.research_cost_usd: price unknown" in first.errors  # never a guessed price
    assert saved.summary["done"] == 3
    assert first.details["report"]["report_id"] == "r-t01"  # the report itself is kept for re-scoring


def test_a_price_table_gives_a_cost(tmp_path):
    result, _ = run("r", "v2", TOPICS[:1], tools(tmp_path, prices={"research": 0.002}), directory=tmp_path)
    assert result.topics[0].system_metrics["research_cost_usd"] == 0.003


def test_resume_does_not_redo_finished_topics(tmp_path):
    calls = []

    def research(topic_id, topic, version):
        calls.append(topic_id)
        if topic_id == "t02" and calls.count("t02") == 1:
            return Research(None, "needs_clarification")  # an error that is not a limit: recorded, run goes on
        return tools(tmp_path).research(topic_id, topic, version)

    first, _ = run("r", "v1", TOPICS, tools(tmp_path, research=research), directory=tmp_path)
    assert [t.status for t in first.topics] == ["done", "error", "done"]
    run("r", "v1", TOPICS, tools(tmp_path, research=research), directory=tmp_path)
    assert calls == ["t01", "t02", "t03", "t02"]  # only the error is tried again
    assert {t.topic_id: t.status for t in load_run("r", tmp_path).topics} == {
        "t01": "done",
        "t02": "done",
        "t03": "done",
    }


def test_the_judge_cap_saves_and_stops_cleanly(tmp_path):
    t = tools(tmp_path)
    t.judge.max_calls = 4
    result, stopped = run("r", "v2", TOPICS, t, directory=tmp_path)
    assert stopped == str(JudgeLimitReached(4))
    assert all(x.status == "done" for x in load_run("r", tmp_path).topics)  # what finished is kept


def test_the_research_budget_stops_before_a_topic(tmp_path):
    result, stopped = run("r", "v2", TOPICS, tools(tmp_path), directory=tmp_path, max_research_calls=30)
    assert stopped == "the research budget of 30 AI calls is used up" and len(result.topics) == 1


def test_a_failing_metric_gives_null_with_a_reason_and_the_topic_still_finishes(tmp_path):
    def broken_structure(prompt):
        if "structure and readability" in prompt:
            return ValueError("too long")
        return PlumbingJudge.reply(prompt)

    result, _ = run("r", "v2", TOPICS[:1], tools(tmp_path, model=RuleModel(rule=broken_structure)), directory=tmp_path)
    topic = result.topics[0]
    assert topic.status == "done" and topic.report_metrics["structure"] is None
    assert "report_metrics.structure: structure judge: the AI refused the request" in topic.errors
    assert topic.report_metrics["citation_validity"] is not None


def test_a_topic_without_saved_pages_is_skipped_never_researched_live(tmp_path):
    def empty(topic_id, topic, version):
        return Research(report() | {"sources": []}, "completed", {"llm_calls": 15})

    result, _ = run("r", "v1", TOPICS[:1], tools(tmp_path, research=empty), directory=tmp_path)
    assert result.topics[0].status == "skipped" and "no saved pages" in result.topics[0].errors[0]


def test_v1_and_v2_read_the_same_saved_pages_and_nothing_live():
    v1, v2 = version_config("v1"), version_config("v2")
    # "frozen": a page or search that is not saved is a miss, never read live (PR #30 review; "readonly" went live)
    assert v1["cache_mode"] == v2["cache_mode"] == "frozen" and v1["cache_dir"] == v2["cache_dir"]


def test_the_run_file_names_every_research_model(monkeypatch):
    from types import SimpleNamespace

    import app.agents.research.config as research_config
    from app.llm import provider
    from eval.run_eval import research_models

    roles = SimpleNamespace(llm_default="", llm_planner="", llm_writer="groq/openai/gpt-oss-120b", llm_verifier="",
                            llm_cheap="")  # fmt: skip
    monkeypatch.setattr(research_config.ResearchConfig, "from_env", classmethod(lambda cls: roles))
    monkeypatch.setattr(provider, "active_provider", lambda cfg=None: "gemini")
    monkeypatch.setattr(provider, "model_key_for", lambda name, cfg=None: f"{name}/flash")
    assert research_models() == {"research": "gemini/flash", "research.writer": "groq/openai/gpt-oss-120b"}


def test_compare_runs_uses_only_topics_finished_in_both(tmp_path):
    run("first", "v1", TOPICS, tools(tmp_path), directory=tmp_path)

    def second_research(topic_id, topic, version):
        if topic_id == "t03":
            return Research(None, "failed")
        return tools(tmp_path).research(topic_id, topic, version)

    run("second", "v2", TOPICS, tools(tmp_path, research=second_research), directory=tmp_path)
    spec = importlib.util.spec_from_file_location("compare_runs", ROOT / "scripts" / "compare_runs.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["compare_runs"] = module
    spec.loader.exec_module(module)
    result = module.compare(load_run("first", tmp_path), load_run("second", tmp_path))
    assert result["topics"] == ["t01", "t02"] and result["only_first"] == ["t03"]
    rows = {r["metric"]: r for r in result["families"]["report_metrics"]}
    assert rows["structure"]["first"] == rows["structure"]["second"] == 4.0 and rows["structure"]["difference"] == 0.0
    text = module.markdown(result)
    assert "| structure | 4 | 4 | +0 |" in text and "Compared on 2 topics" in text


def test_no_ai_for_the_research_stops_the_run_instead_of_a_one_sided_error(tmp_path):
    from app.agents.research.errors import LLMUnavailable

    def down(topic_id, topic, version):
        raise LLMUnavailable()

    result, stopped = run("r", "v1", TOPICS, tools(tmp_path, research=down), directory=tmp_path)
    assert stopped == "the research agent's AI model is down or rate limited; resume the run later"
    assert result.topics == []  # nothing recorded: the topic is simply done again on resume


def test_a_failed_research_run_stops_the_run_too(tmp_path):
    def failed(topic_id, topic, version):
        return Research(None, "failed", {"llm_calls": 1}, ["writer_failed"])

    result, stopped = run("r", "v2", TOPICS, tools(tmp_path, research=failed), directory=tmp_path)
    assert stopped.startswith("the research run failed") and result.topics == []
