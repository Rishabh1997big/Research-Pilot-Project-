"""RA19: property-style checks over 30 seeded fake runs with random outlines, missing pages, page failures and
verification on or off. Plain pytest loops; no new dependency."""

import hashlib
import random

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.agents.research.export import validate_report_json
from app.tools.search import canonical_url
from tests.research.world import World, start_run

TITLES = ["Market size", "Key players", "Charging network", "Battery costs", "Policy and subsidies", "Outlook"]
FAILURES = ["http_error", "blocked", "paywall", "empty", "timeout"]


@pytest.mark.parametrize("seed", range(30))
def test_seeded_runs_keep_every_invariant(config, seed):
    rng = random.Random(seed)
    titles = rng.sample(TITLES, rng.randint(3, 5))
    world = World(titles=titles, pages=rng.randint(1, 4))
    for title in titles:
        for url in world.urls(title, 4):
            if rng.random() < 0.3:
                world.fetcher.add(url, status=rng.choice(FAILURES))
    cfg = config.with_overrides(verify_enabled=rng.random() < 0.5, section_concurrency=rng.randint(1, 3))
    graph = world.graph(cfg, MemorySaver())

    result = graph.invoke(Command(resume={"action": "approve"}), start_run(graph, cfg, f"prop-{seed}"))

    report = result["report"]
    assert validate_report_json(report) == []  # every [n] resolves, every source is cited, texts are never empty
    fetched_ok = {canonical_url(u) for u, p in world.fetcher.pages.items() if p.status == "ok"}
    fetched_ok &= {canonical_url(u) for u in world.fetcher.fetched}
    source_urls = [s["url"] for s in result["sources"].values()]
    assert set(source_urls) <= fetched_ok  # no source without a fetched, usable page
    assert len(source_urls) == len(set(source_urls))  # no duplicate source URLs
    for section in result["sections"].values():
        assert section["content_hash"] == hashlib.sha256(section["raw_text"].encode()).hexdigest()
    passage_ids = [p["passage_id"] for s in result["sections"].values() for p in s["passages"]]
    assert len(passage_ids) == len(set(passage_ids))  # passage ids are unique across sections
    assert len(result["sources"]) == len(set(result["sources"]))
    section_ids = [i["section_id"] for i in result["outline"]]
    assert len(section_ids) == len(set(section_ids))
