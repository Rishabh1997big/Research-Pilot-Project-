"""The research cost estimate: prices per million tokens, a range over the models, only topics finished everywhere."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.estimate_cost import PRICES, cost, estimate, markdown

PRICE_TABLE = {"checked_on": "2026-12-02", "models": {
    "cheap/model": {"input_per_million": 0.1, "output_per_million": 0.5},
    "dear/model": {"input_per_million": 1.0, "output_per_million": 2.0}}}


def topic(tid, tin, tout, status="done"):
    return {"topic_id": tid, "status": status, "system_metrics": {"input_tokens": tin, "output_tokens": tout}}


def test_cost_is_per_million_tokens():
    assert cost(1_000_000, 0, PRICE_TABLE["models"]["cheap/model"]) == 0.1
    assert cost(2_000, 1_000, PRICE_TABLE["models"]["dear/model"]) == (2_000 * 1.0 + 1_000 * 2.0) / 1_000_000


def test_only_topics_finished_in_every_run_are_counted_and_a_range_is_given():
    runs = {"v1": [topic("t1", 1000, 100), topic("t2", 3000, 300)],
            "v2": [topic("t1", 2000, 200), topic("t2", 9999, 999, status="error")]}
    result = estimate(runs, PRICE_TABLE)
    assert result["topics"] == ["t1"]
    v1 = result["runs"]["v1"]
    assert v1["input_tokens"] == 1000 and v1["output_tokens"] == 100
    assert v1["low"] == cost(1000, 100, PRICE_TABLE["models"]["cheap/model"])
    assert v1["high"] == cost(1000, 100, PRICE_TABLE["models"]["dear/model"])


def test_markdown_names_every_model_and_says_the_project_paid_nothing():
    text = markdown(estimate({"v1": [topic("t1", 1000, 100)]}, PRICE_TABLE), PRICE_TABLE)
    assert "cheap/model" in text and "dear/model" in text and "paid 0" in text and "| v1 | 1,000 | 100 |" in text


def test_the_price_table_has_both_models_with_sources():
    table = json.loads(Path(PRICES).read_text())
    for model in ("gemini/gemini-3.1-flash-lite", "groq/openai/gpt-oss-120b"):
        entry = table["models"][model]
        assert entry["input_per_million"] > 0 and entry["output_per_million"] > 0 and entry["sources"]
