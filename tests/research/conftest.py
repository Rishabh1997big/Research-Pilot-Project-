"""Shared fixtures for the research agent tests: fresh fakes, an isolated config and an event recorder."""

from __future__ import annotations

import os

import pytest

from app.agents.research import events
from app.agents.research.config import ResearchConfig
from app.agents.research.deps import make_deps
from tests.research.fakes import FakeClock, FakeFetcher, FakeLLM, FakeSearch


@pytest.fixture
def config(tmp_path, monkeypatch) -> ResearchConfig:
    """Spec defaults, with every folder and database inside tmp_path and no RA_* variables from the environment."""
    for name in list(os.environ):
        if name.upper().startswith("RA_"):
            monkeypatch.delenv(name)
    return ResearchConfig(
        _env_file=None,
        cache_dir=tmp_path / "cache",
        checkpoint_db=tmp_path / "checkpoints.sqlite",
        runs_db=tmp_path / "runs.sqlite",
        prefetch_during_outline=False,  # scripted fakes answer in order; prefetch tests switch it on themselves
    )


@pytest.fixture
def make_llm():
    def make(*replies, responder=None) -> FakeLLM:
        return FakeLLM(replies=list(replies), responder=responder)

    return make


@pytest.fixture
def fake_search() -> FakeSearch:
    return FakeSearch()


@pytest.fixture
def fake_fetcher() -> FakeFetcher:
    return FakeFetcher()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def make_deps_for(config, clock):
    """Deps with a fake LLM (the same one for every role), fake search and fake fetcher."""

    def make(llm, search=None, fetcher=None, cfg=None, **extra):
        return make_deps(
            cfg or config,
            llm_factory=lambda role: llm,
            search=search or FakeSearch(),
            fetcher=fetcher or FakeFetcher(),
            clock=clock,
            **extra,
        )

    return make


@pytest.fixture
def recorded_events():
    """Every event emitted during the test, in a fresh in-memory sink."""
    sink = events.MemorySink()
    previous = events.set_sink(sink)
    yield sink
    events.set_sink(previous)
