"""The app builds its components once, even when a page load sends several requests at the same moment."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.chatbot import deps


def test_parallel_first_requests_build_the_components_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    builds: list[int] = []

    def slow_build() -> Any:
        builds.append(1)
        time.sleep(0.2)  # long enough that the other requests arrive while this one is still building
        return SimpleNamespace(missing={})

    monkeypatch.setattr(deps, "build_components", slow_build)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(components=None)))
    results: list[Any] = []
    barrier = threading.Barrier(8)

    def first_request() -> None:
        barrier.wait()
        results.append(deps.get_components(request))  # type: ignore[arg-type]

    threads = [threading.Thread(target=first_request) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(builds) == 1, "the components were built more than once"
    assert len(results) == 8 and all(r is results[0] for r in results)  # everyone got the same one
