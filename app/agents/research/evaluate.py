"""RA17 (tracker T22, T29): the evaluation entry point and the cost estimate.

    result = run_research_sync("Electric scooters in Testland", {"verify_enabled": False, "version_tag": "v1"})
    result.report_json, result.state_metrics, result.status

run_research_sync() runs one topic end to end without a person and without the API: it builds the graph with an
in-memory checkpointer, approves the outline (or applies `outline_edit`), applies each change request without asking
for confirmation, and returns the final report JSON and metrics. Config overrides choose the version: v1 is
{"verify_enabled": False, "version_tag": "v1"}, v2 {"verify_enabled": True, "version_tag": "v2"}; use
{"cache_mode": "frozen"} so both read the same saved search results and pages and nothing else ("readonly" still
searches and fetches live on a cache miss).

Counters collected in the run's metrics (summed over nodes and phases): llm_calls, input_tokens, output_tokens,
searches, fetches, pages_ok, pages_failed, passages, sources, claims_total, claims_dropped, latency_s, and
section_seconds.<id> per section.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from pydantic import BaseModel

from app.agents.research import prefetch
from app.agents.research.config import ResearchConfig
from app.agents.research.graph import build_graph, config_for
from app.agents.research.state import new_state


class ResearchResult(BaseModel):
    run_id: str
    status: str
    report_json: dict[str, Any] | None
    state_metrics: dict[str, float]
    warnings: list[str]


def run_research_sync(
    topic: str,
    config_overrides: dict[str, Any] | None = None,
    *,
    approve_outline: bool = True,
    outline_edit: list[dict] | None = None,
    change_requests: Iterable[str] = (),
    config: ResearchConfig | None = None,
    review_seconds: float = 0.0,
    **graph_kwargs: Any,
) -> ResearchResult:
    """Run one topic to its report (see the module docstring). graph_kwargs (llm_factory, search, fetcher, clock)
    let tests pass fakes. It never prompts and never needs the API."""
    base = config or ResearchConfig.from_env()
    cfg = base.with_overrides(**{"confirm_changes": False, **(config_overrides or {})})
    graph = build_graph(cfg, checkpointer=MemorySaver(), **graph_kwargs)
    run_id = uuid.uuid4().hex[:12]
    run = config_for(run_id, cfg, topic)

    graph.invoke(new_state(topic, run_id), run)
    if approve_outline and _waiting_for_outline(graph, run):
        if review_seconds > 0:  # a person reading the outline (the background prefetch works meanwhile)
            time.sleep(review_seconds)
        decision: dict[str, Any] = {"action": "approve"}
        if outline_edit is not None:
            decision["outline"] = outline_edit
        graph.invoke(Command(resume=decision), run)
    for text in change_requests:
        if graph.get_state(run).values.get("status") in ("completed", "completed_with_warnings"):
            graph.invoke({"change_text": text}, run)

    values = graph.get_state(run).values
    prefetch.forget(run_id)
    return ResearchResult(
        run_id=run_id,
        status=values.get("status", "failed"),
        report_json=values.get("report"),
        state_metrics=dict(values.get("metrics", {})),
        warnings=list(values.get("warnings", [])),
    )


def _waiting_for_outline(graph: Any, run: dict) -> bool:
    snapshot = graph.get_state(run)
    return any((i.value or {}).get("type") == "outline_review" for t in snapshot.tasks for i in t.interrupts)


def load_price_table(path: str | Path | None = None) -> dict[str, float] | None:
    """The price table from RA_PRICE_TABLE (a JSON file: {"input_per_1m_tokens": 0.15, "output_per_1m_tokens": 0.6}),
    or None when it is not set or cannot be read."""
    path = path or os.environ.get("RA_PRICE_TABLE", "")
    if not path:
        return None
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return table if isinstance(table, dict) else None


def estimate_cost(metrics: dict[str, float], price_table: dict[str, float] | None) -> float | None:
    """Estimated LLM cost in the price table's currency, or None when prices are unknown (prices are never guessed)."""
    if not price_table:
        return None
    try:
        input_price = float(price_table["input_per_1m_tokens"])
        output_price = float(price_table["output_per_1m_tokens"])
    except (KeyError, TypeError, ValueError):
        return None
    tokens_in, tokens_out = metrics.get("input_tokens", 0), metrics.get("output_tokens", 0)
    return round(tokens_in / 1_000_000 * input_price + tokens_out / 1_000_000 * output_price, 6)
