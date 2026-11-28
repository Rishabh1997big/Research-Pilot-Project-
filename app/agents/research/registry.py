"""RA5 (tracker T07): the source registry. A page gets a source id only when it was fetched AND yielded passages.

    source_id, new_passages, update = register(state, page, "s2", passages)    # pure function over the state
    registry = registry_for(run_id, state)                                    # the run's shared, locked registry
    source_id, new_passages, update = registry.register(page, "s2", passages)

Rules:
- A page whose canonical final URL (or exact text) is already registered keeps its source id; the passages are
  added for this section only.
- Otherwise it gets S{sources_counter + 1}; passages get P{passages_counter + 1}, ... Ids are never reused or
  renumbered within a run (a gap is fine; the compiler gives readers their own [1], [2] numbers).
- A page with no passages gets no source id.
- Registering the same page and passages for the same section twice changes nothing (rule R6: a resumed node may
  run again).

register() is pure. Sections are researched in parallel threads, though, and two of them must never hand out the
same id; so the graph uses one SourceRegistry per run, which applies register() under a lock to its own copy of the
registry state. It is rebuilt from the graph state after a restart.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

from app.agents.research.schemas import PageResult, Passage, Source
from app.tools.search import canonical_url, domain_of


def register(
    state: dict[str, Any], page: PageResult, section_id: str, passages: list[str], now: datetime | None = None
) -> tuple[str | None, list[dict], dict[str, Any]]:
    """(source_id, new passage dicts, state update) for a page read for a section. (None, [], {}) when the page
    gave no passages. The update holds new or unchanged "sources" entries and the id counters."""
    if not passages:
        return None, [], {}
    sources: dict[str, dict] = state.get("sources", {})
    sources_counter = max(state.get("sources_counter", 0), _highest(sources, "S"))
    all_passages = [p for s in state.get("sections", {}).values() for p in s.get("passages", [])]
    passages_counter = max(state.get("passages_counter", 0), _highest({p["passage_id"]: p for p in all_passages}, "P"))

    url = canonical_url(page.final_url or page.url)
    source_id = next(
        (
            sid
            for sid, s in sources.items()
            if canonical_url(s["url"]) == url or (page.content_hash and s.get("content_hash") == page.content_hash)
        ),
        None,
    )
    update: dict[str, Any] = {}
    if source_id is None:
        sources_counter += 1
        source_id = f"S{sources_counter}"
        source = Source(
            source_id=source_id,
            url=canonical_url(page.final_url or page.url, keep_www=True),  # matched by `url`, shown as fetched
            title=page.title.strip() or domain_of(url),
            domain=domain_of(url),
            fetched_at=(now or datetime.now(UTC)).isoformat(timespec="seconds"),
            content_hash=page.content_hash,
        )
        update["sources"] = {source_id: source.model_dump()}

    existing = {(p["source_id"], p["text"]) for p in state.get("sections", {}).get(section_id, {}).get("passages", [])}
    new_passages: list[dict] = []
    for text in passages:
        if (source_id, text) in existing:
            continue
        existing.add((source_id, text))
        passages_counter += 1
        new_passages.append(
            Passage(
                passage_id=f"P{passages_counter}", source_id=source_id, section_id=section_id, text=text
            ).model_dump()
        )
    update["sources_counter"] = sources_counter
    update["passages_counter"] = passages_counter
    return source_id, new_passages, update


class SourceRegistry:
    """register() under a lock, on a private copy of the registry state that every call updates."""

    def __init__(self, state: dict[str, Any]) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "sources": dict(state.get("sources", {})),
            "sources_counter": state.get("sources_counter", 0),
            "passages_counter": state.get("passages_counter", 0),
            "sections": {
                sid: {"passages": list(s.get("passages", []))} for sid, s in state.get("sections", {}).items()
            },
        }

    def register(
        self, page: PageResult, section_id: str, passages: list[str], now: datetime | None = None
    ) -> tuple[str | None, list[dict], dict[str, Any]]:
        with self._lock:
            source_id, new_passages, update = register(self._state, page, section_id, passages, now)
            if source_id is None:
                return None, [], {}
            self._state["sources"].update(update.get("sources", {}))
            self._state["sources_counter"] = update["sources_counter"]
            self._state["passages_counter"] = update["passages_counter"]
            section = self._state["sections"].setdefault(section_id, {"passages": []})
            section["passages"].extend(new_passages)
            # Always hand back the record of the id that was used, not only when it was created: if the update that
            # created it was lost (a worker that failed after registering, a stopped fix round), the next section
            # that reuses the id must still bring the source into the graph state, or its citations dangle.
            update["created"] = "sources" in update
            update["sources"] = {source_id: dict(self._state["sources"][source_id])}
            return source_id, new_passages, update

    def source(self, source_id: str) -> dict | None:
        with self._lock:
            return self._state["sources"].get(source_id)

    def counters(self) -> dict[str, int]:
        with self._lock:
            return {
                "sources_counter": self._state["sources_counter"],
                "passages_counter": self._state["passages_counter"],
            }


_registries: dict[str, SourceRegistry] = {}
_registries_lock = threading.Lock()


def registry_for(run_id: str, state: dict[str, Any]) -> SourceRegistry:
    """The run's registry in this process, built from `state` the first time."""
    with _registries_lock:
        if run_id not in _registries:
            _registries[run_id] = SourceRegistry(state)
        return _registries[run_id]


def forget_registry(run_id: str) -> None:
    with _registries_lock:
        _registries.pop(run_id, None)


def _highest(items: dict[str, Any], prefix: str) -> int:
    numbers = [int(key[len(prefix) :]) for key in items if key.startswith(prefix) and key[len(prefix) :].isdigit()]
    return max(numbers, default=0)
