"""The services every node needs, injected once when the graph is built (so tests pass fakes):

    deps = make_deps(config)                                          # the real LLM, search and reader
    deps = make_deps(config, llm_factory=lambda role: fake_llm, search=FakeSearch(), fetcher=FakeFetcher())

Nodes are plain functions node(state, deps) -> state update; graph.py binds deps to them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.agents.research.budgets import SYSTEM_CLOCK, Clock, RunBudget, budget_for
from app.agents.research.config import ResearchConfig
from app.agents.research.llm import LLMAccess, LLMFactory
from app.agents.research.schemas import PageResult
from app.tools.cache import DiskCache
from app.tools.search import SearchProvider


class PageFetcher(Protocol):
    def fetch(self, url: str) -> PageResult: ...  # never raises; failures are statuses


@dataclass
class Deps:
    config: ResearchConfig
    llm: LLMAccess
    search: SearchProvider
    fetcher: PageFetcher
    clock: Clock = SYSTEM_CLOCK
    search_cache: DiskCache | None = None
    page_cache: DiskCache | None = None
    extra: dict[str, Any] = field(default_factory=dict)  # e.g. a KB delivery function (RA16)

    def budget(self, state: dict[str, Any]) -> RunBudget:
        """The run's budget for the current phase (created from the run's metrics if this process has none)."""
        return budget_for(state["run_id"], self.config, self.clock, counts=state.get("metrics"))


def make_deps(
    config: ResearchConfig,
    *,
    llm_factory: LLMFactory | None = None,
    search: SearchProvider | None = None,
    fetcher: PageFetcher | None = None,
    clock: Clock | None = None,
    **extra: Any,
) -> Deps:
    if search is None:
        from app.tools.search import default_search_provider

        search = default_search_provider()
    if fetcher is None:
        from app.tools.reader import HttpFetcher

        fetcher = HttpFetcher(config, clock=clock)

    def cache(name: str) -> DiskCache | None:
        if config.cache_mode == "off":
            return None
        return DiskCache(config.cache_dir / name, config.cache_ttl_hours, config.cache_mode)

    return Deps(
        config=config,
        llm=LLMAccess(config, factory=llm_factory),
        search=search,
        fetcher=fetcher,
        clock=clock or SYSTEM_CLOCK,
        search_cache=cache("search"),
        page_cache=cache("pages"),
        extra=extra,
    )
