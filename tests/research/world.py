"""A fake world for whole-graph tests: a fake web (search + pages) and a fake LLM that answers every prompt of the
research agent deterministically, from the prompt itself (sections run in parallel, so replies cannot be in order).
"""

from __future__ import annotations

import re
import threading
from typing import Any

from app.agents.research.graph import build_graph, config_for
from app.agents.research.state import new_state
from tests.research import replies
from tests.research.fakes import FakeFetcher, FakeLLM, FakeSearch

SECTION = re.compile(r"Section: (.*?)\. Goal:")
PASSAGE = re.compile(r'<passage id="(P\d+)" source="(S\d+)">(.*?)</passage>', re.S)
NUMBERED = re.compile(r"^(\d+)\. (.*) \(sources: ([^)]*)\)$", re.M)


def slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")


class World:
    def __init__(self, titles=("Market size", "Key players", "Charging network"), pages: int = 3) -> None:
        self.titles = list(titles)
        self.search = FakeSearch()
        self.fetcher = FakeFetcher()
        self.llm = FakeLLM(responder=self.respond)
        self.triage_reply: dict = replies.triage()
        self.verdicts: dict[str, str] = {}  # sentence substring -> "yes" | "partial" | "no"
        self.change_actions: list[dict] = []
        self.failing_writers: set[str] = set()
        self.prompts_by_kind: dict[str, int] = {}
        self.triage_gate: threading.Event | None = None  # set it to make triage wait (a run that is "working")
        self.fetch_gate: threading.Event | None = None  # set it to make page fetches wait
        for title in self.titles:
            self.add_section_pages(title, pages)
        fetch = self.fetcher.fetch

        def gated_fetch(url: str):
            if self.fetch_gate is not None:
                self.fetch_gate.wait(30)
            return fetch(url)

        self.fetcher.fetch = gated_fetch

    # ---- the fake web ----

    def urls(self, title: str, pages: int = 3, start: int = 1) -> list[str]:
        return [f"https://{slug(title)}-{n}.example.org/article" for n in range(start, start + pages)]

    def add_section_pages(self, title: str, pages: int = 3, start: int = 1) -> list[str]:
        urls = self.urls(title, pages, start)
        for query in (f"{title} query 1", f"{title} query 2", f"{title} query 3", f"{title} query 4"):
            self.search.add(query, *urls)
        for n, url in enumerate(urls, start=start):
            self.fetcher.add(url, page_text(title, n), title=f"{title} report {n}")
        return urls

    def fail_pages(self, title: str, status: str = "http_error") -> None:
        for url in self.urls(title, 10):
            self.fetcher.add(url, status=status)

    # ---- the fake LLM ----

    def respond(self, messages) -> Any:
        text = "\n".join(m.text for m in messages)
        if "intake step of a research assistant" in text:
            if self.triage_gate is not None:
                self.triage_gate.wait(30)
            return self._count("triage", self.triage_reply)
        if "You plan a research report" in text:
            return self._count("plan", replies.plan(titles=self.titles))
        if "web search queries" in text:
            title = SECTION.search(text).group(1)
            done = self.prompts_by_kind.get(f"queries:{title}", 0)
            self.prompts_by_kind[f"queries:{title}"] = done + 1
            return replies.queries(f"{title} query {2 * done % 4 + 1}", f"{title} query {2 * done % 4 + 2}")
        if "You write ONE section" in text:
            title = SECTION.search(text).group(1)
            self._count("write", None)
            if title in self.failing_writers:
                raise RuntimeError("writer exploded")
            return written_from(text)
        if "strict fact checker" in text:
            self._count("verify", None)
            checks = [
                {"i": int(i), "verdict": self._verdict(sentence), "reason": "checked"}
                for i, sentence, _ in NUMBERED.findall(text)
            ]
            return {"checks": checks}
        if "change request for a research report" in text:
            self._count("change", None)
            return {"actions": self.change_actions}
        raise AssertionError(f"Unexpected prompt: {text[:200]}")

    def _verdict(self, sentence: str) -> str:
        return next((v for key, v in self.verdicts.items() if key in sentence), "yes")

    def _count(self, kind: str, reply: Any) -> Any:
        self.prompts_by_kind[kind] = self.prompts_by_kind.get(kind, 0) + 1
        return reply

    # ---- running ----

    def graph(self, config, saver, clock=None, **deps_extra):
        from app.agents.research.deps import make_deps

        deps = make_deps(config, llm_factory=lambda role: self.llm, search=self.search, fetcher=self.fetcher,
                         clock=clock, **deps_extra)  # fmt: skip
        return build_graph(config, checkpointer=saver, deps=deps)


def page_text(title: str, n: int) -> str:
    words = title.lower()
    return "\n\n".join(
        f"In Testland the {words} figure in report {n} part {p} was {n * 100 + p * 7} units, and observers expect "
        f"the {words} to keep changing over the coming year."
        for p in range(3)
    )


def written_from(prompt: str) -> dict:
    """One sentence per source: the first sentence of its first passage, cited, so every number checks out."""
    seen: set[str] = set()
    sentences = []
    for _, source_id, text in PASSAGE.findall(prompt):
        if source_id in seen:
            continue
        seen.add(source_id)
        first = text.split(", and observers")[0].strip()
        sentences.append(replies.sentence(f"{first}.", source_id))
    return replies.written(sentences)


def start_run(graph, config, run_id: str, topic: str = "Electric scooters in Testland"):
    cfg = config_for(run_id, config, topic)
    graph.invoke(new_state(topic, run_id), cfg)
    return cfg
