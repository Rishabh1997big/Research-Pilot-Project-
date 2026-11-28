"""Deterministic fake runs (fixed clock, one section at a time), for golden files and contract samples.

uv run python -m tests.research.scenarios      # rewrites contracts/samples/research_*.json
"""

from __future__ import annotations

import os

os.environ["LANGSMITH_TRACING"] = "false"  # fake runs never go to LangSmith (set before app.config loads .env)

import json  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

import httpx  # noqa: E402
from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.types import Command  # noqa: E402

from app.agents.research.config import ResearchConfig  # noqa: E402
from tests.research.fakes import FakeClock  # noqa: E402
from tests.research.world import World, page_text, start_run  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "contracts" / "samples"
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


def _config(**overrides) -> ResearchConfig:
    base = ResearchConfig(
        _env_file=None, cache_mode="off", section_concurrency=1, max_run_seconds=100_000,
        prefetch_during_outline=False,  # scripted scenarios read pages in a fixed order
    )  # fmt: skip
    return base.with_overrides(**overrides)


def basic_report(change: bool = False) -> dict:
    """A verified three-section report; with change=True, after "Make section 2 more detailed" was applied."""
    clock = FakeClock()
    world = World()
    cfg = _config(confirm_changes=False)
    graph = world.graph(cfg, MemorySaver(), clock=clock)
    run = start_run(graph, cfg, "golden-basic" if not change else "golden-change")
    result = graph.invoke(Command(resume={"action": "approve"}), run)
    if change:
        new_urls = world.urls("Key players", 2, start=4)  # what the extra search round finds
        for query in ("Key players query 3", "Key players query 4"):
            world.search.add(query, *new_urls)
        for n, url in enumerate(new_urls, start=4):
            world.fetcher.add(url, page_text("Key players", n))
        world.change_actions = [{"type": "expand_section", "section_id": "s2", "title": "", "instructions": "",
                                 "position": None, "message": ""}]  # fmt: skip
        result = graph.invoke({"change_text": "Make section 2 more detailed"}, run)
    return result["report"]


def no_info_report() -> dict:
    clock = FakeClock()
    world = World()
    world.fail_pages("Key players")
    cfg = _config()
    graph = world.graph(cfg, MemorySaver(), clock=clock)
    return graph.invoke(Command(resume={"action": "approve"}), start_run(graph, cfg, "sample-no-info"))["report"]


def broken_source_report() -> dict:
    clock = FakeClock()
    world = World()
    dead = world.urls("Market size")[0]
    fetch = world.fetcher.fetch

    def fetch_and_age(url):
        page = fetch(url)
        clock.advance(4000)
        return page

    world.fetcher.fetch = fetch_and_age
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404 if str(r.url) == dead else 200)))
    cfg = _config()
    graph = world.graph(cfg, MemorySaver(), clock=clock, url_client=client, resolver=PUBLIC)
    return graph.invoke(Command(resume={"action": "approve"}), start_run(graph, cfg, "sample-broken-source"))["report"]


SAMPLE_BUILDERS = {
    "research_normal.json": basic_report,
    "research_no_info_section.json": no_info_report,
    "research_broken_source.json": broken_source_report,
}


def write_samples() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory():
        for name, build in SAMPLE_BUILDERS.items():
            (SAMPLES / name).write_text(json.dumps(build(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_samples()
