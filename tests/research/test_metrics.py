import json

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.evaluate import ResearchResult, estimate_cost, load_price_table, run_research_sync
from app.agents.research.export import validate_report_json
from app.agents.research.graph import config_for
from scripts.research_compare import compare, table
from tests.research.world import World, start_run


def world_kwargs(world: World) -> dict:
    return {"llm_factory": lambda role: world.llm, "search": world.search, "fetcher": world.fetcher}


def test_counters_add_up_for_a_fake_run(config):
    cfg = config.with_overrides(verify_enabled=False)
    world = World()
    graph = world.graph(cfg, MemorySaver())

    result = graph.invoke(Command(resume={"action": "approve"}), start_run(graph, cfg, "metrics-run"))

    metrics = result["metrics"]
    assert metrics["llm_calls"] == 8  # triage, planner, 3 x queries, 3 x writer
    assert metrics["input_tokens"] == 800 and metrics["output_tokens"] == 160  # the fake reports 100/20 per call
    assert metrics["searches"] == 6 and metrics["fetches"] == 9 and metrics["pages_ok"] == 9
    assert metrics["sources"] == 9 and metrics["passages"] == 27
    assert metrics["claims_total"] == 9 and metrics["claims_dropped"] == 0
    assert metrics["latency_s"] >= 0
    assert {k for k in metrics if k.startswith("section_seconds.")} == {f"section_seconds.s{n}" for n in (1, 2, 3)}
    assert result["report"]["metrics"]["llm_calls"] == 8


def test_tracing_metadata_has_the_version_and_no_raw_topic(config):
    cfg = config.with_overrides(version_tag="v2")

    run = config_for("abc123", cfg, topic="Electric scooters in Testland")

    assert run["metadata"]["version_tag"] == "v2" and run["tags"] == ["research", "v2"]
    assert len(run["metadata"]["topic_hash"]) == 40 and "Testland" not in json.dumps(run)
    assert run["metadata"]["verify_enabled"] is True


def test_run_research_sync_returns_the_contract_json(config):
    world = World()

    result = run_research_sync("Electric scooters in Testland", {"verify_enabled": False}, config=config,
                               **world_kwargs(world))  # fmt: skip

    assert isinstance(result, ResearchResult) and result.status == "completed"
    assert validate_report_json(result.report_json) == []
    assert result.state_metrics["llm_calls"] == 8


def test_run_research_sync_applies_an_outline_edit_and_change_requests(config):
    world = World(titles=("Market size", "Key players", "Charging network"))
    # The edited items carry no ids, so they become new sections s4..s6; "1" is the first section by position.
    world.change_actions = [{"type": "shorten_section", "section_id": "1", "title": "", "instructions": "",
                             "position": None, "message": ""}]  # fmt: skip
    edit = [{"title": t, "goal": f"What about {t}?", "subtopics": ["a"]} for t in ("Key players", "Market size",
                                                                                   "Charging network")]  # fmt: skip

    result = run_research_sync("Electric scooters in Testland", {"verify_enabled": False}, outline_edit=edit,
                               change_requests=["Shorten section 1"], config=config, **world_kwargs(world))  # fmt: skip

    assert [s["title"] for s in result.report_json["sections"]] == ["Key players", "Market size", "Charging network"]
    assert result.report_json["version"] == 2


def test_v1_and_v2_differ_only_in_verification_when_the_verifier_finds_nothing(config):
    cfg = config.with_overrides(section_concurrency=1)
    v1 = run_research_sync("Electric scooters in Testland", {"verify_enabled": False, "version_tag": "v1"},
                           config=cfg, **world_kwargs(World()))  # fmt: skip
    v2 = run_research_sync("Electric scooters in Testland", {"verify_enabled": True, "version_tag": "v2"},
                           config=cfg, **world_kwargs(World()))  # fmt: skip

    one, two = v1.report_json, v2.report_json
    assert [s["text"] for s in one["sections"]] == [s["text"] for s in two["sections"]]
    assert [s["content_hash"] for s in one["sections"]] == [s["content_hash"] for s in two["sections"]]
    assert one["verification"] == {"enabled": False}
    assert two["verification"]["enabled"] is True and two["verification"]["dropped"] == 0
    assert {s["status"] for s in one["sources"]} == {"unverified"}
    assert {s["status"] for s in two["sources"]} == {"verified"}


def test_parallel_sections_give_the_same_report_text(config):
    reports = [
        run_research_sync(
            "Electric scooters in Testland", {"verify_enabled": False}, config=config, **world_kwargs(World())
        ).report_json  # fmt: skip
        for _ in range(2)
    ]

    assert [s["text"] for s in reports[0]["sections"]] == [s["text"] for s in reports[1]["sections"]]


def test_the_compare_script_skips_finished_topics(tmp_path):
    calls: list[tuple[str, str]] = []

    def fake_run(topic, overrides):
        calls.append((topic, overrides["version_tag"]))
        return ResearchResult(run_id="r", status="completed", report_json={"sections": [], "sources": []},
                              state_metrics={"llm_calls": 3, "latency_s": 1.5}, warnings=[])  # fmt: skip

    topics = [{"id": "t01", "topic": "First"}, {"id": "t02", "topic": "Second"}]
    path = tmp_path / "results.json"

    compare(topics, path, max_topics=1, run=fake_run)
    results = compare(topics, path, run=fake_run)

    assert calls == [("First", "v1"), ("First", "v2"), ("Second", "v1"), ("Second", "v2")]
    assert set(json.loads(path.read_text())["runs"]) == {"t01:v1", "t01:v2", "t02:v1", "t02:v2"}
    assert "t02" in table(results) and "llm_calls" in table(results)


def test_estimated_cost_needs_a_price_table(tmp_path, monkeypatch):
    metrics = {"input_tokens": 2_000_000, "output_tokens": 500_000}
    monkeypatch.delenv("RA_PRICE_TABLE", raising=False)

    assert estimate_cost(metrics, load_price_table()) is None
    assert estimate_cost(metrics, {"input_per_1m_tokens": 0.5}) is None
    table_file = tmp_path / "prices.json"
    table_file.write_text(json.dumps({"input_per_1m_tokens": 0.5, "output_per_1m_tokens": 2.0}))
    monkeypatch.setenv("RA_PRICE_TABLE", str(table_file))
    assert estimate_cost(metrics, load_price_table()) == pytest.approx(2.0)
