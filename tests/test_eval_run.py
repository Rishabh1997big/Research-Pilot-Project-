"""E7: the evaluation runner (--fake, resume, failures, settings) and compare_runs (no network, no keys)."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from eval import run_eval
from eval.judge import JudgeLimitReached
from eval.results import RunResult, TopicResult, load_run, save_run

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_runs  # noqa: E402


def args(tmp_path, *extra: str) -> list[str]:
    return ["--version", "v1", "--fake", "--run-name", "r1", "--results-dir", str(tmp_path / "results"),
            "--cache-dir", str(tmp_path / "cache"), *extra]  # fmt: skip


@pytest.fixture
def stages(tmp_path):
    return run_eval.fake_stages(tmp_path / "cache" / "judge-fake")


def test_fake_run_end_to_end(tmp_path, stages):
    code = run_eval.main(args(tmp_path, "--topics", "t01,t02"), stages=stages)

    run = load_run("r1", tmp_path / "results")
    assert code == 0 and run.finished_at is not None
    assert [t.status for t in run.topics] == ["done", "done"]
    topic = run.topics[0]
    for name in ("citation_validity", "hallucination_rate", "structure_mean", "coverage", "words_total"):
        assert topic.report_metrics[name] is not None
    for name in ("refusal_recall", "wrong_refusal_rate", "retrieval_hit_rate", "faithfulness", "context_recall"):
        assert topic.chatbot_metrics[name] is not None
    assert topic.system_metrics["llm_calls"] == 3.0 and topic.system_metrics["chat_latency_p95_ms"] == 12.0
    assert topic.system_metrics["cost"] is None
    assert any(e.metric == "system_metrics.cost" and e.reason == "price unknown" for e in topic.errors)
    assert run.summary["topics_done"] == 2 and run.summary["report_metrics.citation_validity"] == 1.0
    details = json.loads((tmp_path / "results" / "r1" / "t01.json").read_text(encoding="utf-8"))
    expected = {"report", "citations", "grounding", "structure", "coverage", "chat_outcomes", "chat_quality"}
    assert expected <= set(details)
    assert run.prompt_versions["citation_support"] == "citation-support-v1"


def test_a_price_table_gives_a_cost(tmp_path, stages):
    table = tmp_path / "prices.json"
    table.write_text(json.dumps({"input_per_1m_tokens": 1.0, "output_per_1m_tokens": 2.0}), encoding="utf-8")
    run_eval.main(args(tmp_path, "--topics", "t01", "--price-table", str(table)), stages=stages)

    assert load_run("r1", tmp_path / "results").topics[0].system_metrics["cost"] == round(900 / 1e6 + 600 / 1e6, 6)


def test_resume_after_a_stop_does_not_redo_finished_topics(tmp_path, stages):
    calls: list[str] = []
    research = stages.research

    def counting(topic, topic_id, cap):
        calls.append(topic_id)
        return research(topic, topic_id, cap)

    stages = replace(stages, research=counting)
    first = run_eval.main(args(tmp_path, "--topics", "t01,t02,t03", "--max-llm-calls", "90"), stages=stages)
    run = load_run("r1", tmp_path / "results")
    assert first == 2 and [t.topic_id for t in run.topics] == ["t01"] and run.finished_at is None

    second = run_eval.main(args(tmp_path, "--topics", "t01,t02,t03", "--resume", "--max-llm-calls", "1000"),
                           stages=stages)  # fmt: skip
    run = load_run("r1", tmp_path / "results")
    assert second == 0 and [t.topic_id for t in run.topics] == ["t01", "t02", "t03"]
    assert calls == ["t01", "t02", "t03"]  # t01 was not researched again


def test_an_existing_run_needs_resume(tmp_path, stages):
    run_eval.main(args(tmp_path, "--topics", "t01"), stages=stages)
    with pytest.raises(SystemExit):
        run_eval.main(args(tmp_path, "--topics", "t01"), stages=stages)


def test_a_failing_metric_gives_null_with_a_reason_and_the_topic_goes_on(tmp_path, stages):
    def broken_pages(url):
        raise RuntimeError("page store down")

    run_eval.main(args(tmp_path, "--topics", "t01"), stages=replace(stages, pages=broken_pages))
    topic = load_run("r1", tmp_path / "results").topics[0]

    assert topic.status == "done"
    assert topic.report_metrics["citation_validity"] is None and topic.report_metrics["hallucination_rate"] is None
    assert any(e.metric == "report_metrics.citation_validity" and "page store down" in e.reason for e in topic.errors)
    assert topic.report_metrics["structure_mean"] is not None and topic.chatbot_metrics["faithfulness"] is not None


def test_a_failing_topic_never_stops_the_run(tmp_path, stages):
    def research(topic, topic_id, cap):
        if topic_id == "t01":
            return run_eval.ResearchOutcome("failed", None, {"llm_calls": 2.0}, error="planner crashed")
        return stages.research(topic, topic_id, cap)

    code = run_eval.main(args(tmp_path, "--topics", "t01,t02"), stages=replace(stages, research=research))
    run = load_run("r1", tmp_path / "results")

    assert code == 0 and [t.status for t in run.topics] == ["error", "done"]
    assert run.topics[0].errors[0].reason == "planner crashed"


def test_a_free_limit_stop_saves_and_exits_cleanly(tmp_path, stages, capsys):
    def chat(report, questions):
        if report["report_id"] == "fake-t02":
            raise JudgeLimitReached("rate-limited 3 times in a row")
        return stages.chat(report, questions)

    code = run_eval.main(args(tmp_path, "--topics", "t01,t02"), stages=replace(stages, chat=chat))
    run = load_run("r1", tmp_path / "results")

    assert code == 2 and [t.topic_id for t in run.topics] == ["t01"]  # t02 is redone on resume
    assert "--resume" in capsys.readouterr().out


def test_a_report_cut_short_by_a_limit_is_an_error_and_redone(tmp_path, stages):
    from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT

    def research(topic, topic_id, cap):
        outcome = stages.research(topic, topic_id, cap)
        outcome.report["sections"][1]["text"] = FAILED_TEXT if topic_id == "t01" else NO_INFO_TEXT
        return outcome

    run_eval.main(args(tmp_path, "--topics", "t01,t02"), stages=replace(stages, research=research))
    run = load_run("r1", tmp_path / "results")

    assert [t.status for t in run.topics] == ["error", "done"]  # "no reliable information" is a real result
    assert "research incomplete: sections s2" in run.topics[0].errors[0].reason


def test_a_topic_without_frozen_pages_is_skipped_not_fetched(tmp_path, stages):
    called: list[str] = []

    def research(topic, topic_id, cap):
        called.append(topic_id)
        return stages.research(topic, topic_id, cap)

    run_eval.main(args(tmp_path, "--topics", "t01,t02"),
                  stages=replace(stages, research=research, has_pages=lambda tid: tid != "t02"))  # fmt: skip
    run = load_run("r1", tmp_path / "results")

    assert [t.status for t in run.topics] == ["done", "skipped"] and called == ["t01"]
    assert "no frozen pages" in run.topics[1].errors[0].reason


def test_v1_and_v2_get_the_same_cache_settings():
    v1 = run_eval.research_overrides("v1", 150, 10)
    v2 = run_eval.research_overrides("v2", 150, 10)

    differs = {k for k in v1.keys() | v2.keys() if v1.get(k) != v2.get(k)}
    assert differs == {"verify_enabled", "version_tag"}
    assert v1["cache_mode"] == "readonly" and v1["cache_dir"] == v2["cache_dir"] == str(run_eval.RESEARCH_CACHE_DIR)
    assert v1["kb_mode"] == "off" and "data" not in Path(v1["runs_db"]).relative_to(run_eval.ROOT).parts[:1]


def test_research_uses_one_pinned_model_for_every_role_with_no_fallback(monkeypatch):
    from app.llm import provider

    built, structured = [], []
    monkeypatch.setattr(provider, "get_chat_model", lambda name, temperature=0.0, cfg=None, **k: built.append(name)
                        or f"chat-{name}")  # fmt: skip
    monkeypatch.setattr(provider, "structured_output", lambda chat, name, schema: structured.append((chat, name))
                        or "structured")  # fmt: skip
    monkeypatch.setattr(provider, "with_fallback", lambda *a, **k: pytest.fail("research must not get a fallback"))
    monkeypatch.setattr(provider, "model_key_for", lambda name, cfg=None: f"{name}/pinned-model")

    factory, name = run_eval.pinned_research_factory("groq/openai/gpt-oss-120b")
    planner, writer = factory("planner"), factory("writer")

    assert planner is writer and built == ["groq"] and name == "groq/pinned-model"
    assert planner.with_structured_output(dict) == "structured" and structured == [("chat-groq", "groq")]


def frozen_cache(tmp_path, entries: list[tuple[str, bool, list[str]]]) -> Path:
    folder = tmp_path / "search"
    folder.mkdir()
    for i, (query, recent, urls) in enumerate(entries):
        key = f"search|tavily+ddgs+wikipedia|{int(recent)}|8|{query}"
        hits = [{"url": u, "title": u, "snippet": "", "rank": r} for r, u in enumerate(urls)]
        (folder / f"{i}.json").write_text(json.dumps({"key": key, "stored_at": 0, "value": hits}), encoding="utf-8")
    return folder


def test_frozen_search_answers_a_reworded_query_with_the_nearest_frozen_one(tmp_path):
    folder = frozen_cache(tmp_path, [
        ("challenges facing electric two-wheeler adoption in india", True, ["https://a.example/ev"]),
        ("government policies and support for seaweed farming in gujarat", False, ["https://b.example/sea"]),
        ("other provider query", False, ["https://c.example"]),
    ])  # fmt: skip
    (folder / "x.json").write_text(json.dumps({"key": "search|ddgs|0|8|electric two-wheeler india",
                                               "value": [{"url": "https://wrong.example"}]}), encoding="utf-8")
    search = run_eval.FrozenSearch(folder, "tavily+ddgs+wikipedia")

    hits = search.search("electric two-wheeler sales growth India 2025", 8, recent=False)  # flag differs: still used
    assert [h.url for h in hits] == ["https://a.example/ev"]  # never the other provider's entry
    assert [h.url for h in search.search("seaweed farming Gujarat government schemes", 8)] == ["https://b.example/sea"]
    assert search.search("best pizza recipes in Naples", 8) == []  # unrelated: nothing, never the web
    assert (search.nearest, search.unmatched) == (2, 1)


def test_frozen_search_needs_enough_shared_words(tmp_path):
    folder = frozen_cache(tmp_path, [("electric scooters india market", False, ["https://a.example"])])
    search = run_eval.FrozenSearch(folder, "tavily+ddgs+wikipedia")

    assert search.search("india cricket", 8) == []  # one shared word is not enough
    assert search.search("electric scooters india", 8) != []


# ---- compare_runs ----


def make(name: str, tag: str, values: dict[str, dict[str, float | None]]) -> RunResult:
    topics = []
    for tid, metrics in values.items():
        t = TopicResult(topic_id=tid, topic=f"Topic {tid}", status="done")
        for key, value in metrics.items():
            if value is None:
                t.fail_metric("report_metrics", key, "judge failed")
            else:
                t.set_metric("report_metrics", key, value)
        topics.append(t)
    return RunResult(run_name=name, version_tag=tag, topics=topics)


def test_compare_runs_on_two_small_run_files(tmp_path, capsys):
    save_run(make("a", "v1", {"t01": {"citation_validity": 0.5, "coverage": 0.6}, "t02": {"citation_validity": 0.7,
                                                                                         "coverage": None}}), tmp_path)
    b = make("b", "v2", {"t01": {"citation_validity": 0.8, "coverage": 0.6}, "t02": {"citation_validity": 0.9,
                                                                                    "coverage": 0.8}})
    b.topics.append(TopicResult(topic_id="t03", topic="x", status="error", errors=[{"reason": "boom"}]))
    save_run(b, tmp_path)

    out = tmp_path / "compare.md"
    assert compare_runs.main(["a", "b", "--results-dir", str(tmp_path), "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| citation_validity | 0.6 | 0.85 | +0.25 |" in text  # overall: mean over t01 and t02
    assert "| coverage | 0.6 | 0.7 | +0.1 |" in text  # a null is left out of the mean, not counted as 0
    assert "### Report metrics: t02" in text and "| coverage | - | 0.8 | - |" in text
    assert "Topics not finished in both runs: t03" in text
