"""Test fakes for the research agent (spec RA0): no network, no API keys.

FakeLLM      scripted chat model: replies in order, or computed from the prompt by a responder
FakeSearch   SearchProvider: query -> hits, can fail N times with SearchUnavailable
FakeFetcher  PageFetcher: url -> PageResult, or an "ok" result built from a fixture page
FakeClock    monotonic and wall time that only move when told to
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import ConfigDict, PrivateAttr

from app.agents.research.errors import SearchUnavailable
from app.agents.research.schemas import PageResult, SearchHit

FIXTURES = Path(__file__).parent / "fixtures" / "pages"
USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


class FakeLLM(BaseChatModel):
    """Replies with the scripted items in order. An item can be:
    - a string, dict or list (dicts and lists are sent as JSON text), or an AIMessage,
    - the class Exception, which raises RuntimeError("scripted failure"),
    - an exception instance, which is raised as it is.
    With `responder`, each reply is responder(messages) instead (for parallel sections, where order is not fixed).
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    replies: list[Any] = []
    responder: Callable[[list[BaseMessage]], Any] | None = None
    prompts: list[list[BaseMessage]] = []
    calls: int = 0
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        with self._lock:
            self.calls += 1
            self.prompts.append(list(messages))
            if self.responder is not None:
                item = self.responder(list(messages))
            elif self.replies:
                item = self.replies.pop(0)
            else:
                raise RuntimeError("FakeLLM has no scripted reply left")
        if item is Exception:
            raise RuntimeError("scripted failure")
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, AIMessage):
            message = item
        elif isinstance(item, dict | list):
            message = AIMessage(content=json.dumps(item), usage_metadata=USAGE)
        else:
            message = AIMessage(content=str(item), usage_metadata=USAGE)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def with_structured_output(self, schema: Any, **kwargs: Any):
        def parse(messages: Any) -> Any:
            text = self.invoke(messages).text
            try:
                return schema.model_validate(_json_in(text))
            except Exception as exc:
                raise OutputParserException(f"Invalid {schema.__name__}", llm_output=text) from exc

        return RunnableLambda(parse)

    def prompt_texts(self) -> list[str]:
        return ["\n".join(m.text for m in prompt) for prompt in self.prompts]


def _json_in(text: str) -> Any:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object")
    return json.loads(text[start : end + 1])


class FakeSearch:
    name = "fake"

    def __init__(self, results: dict[str, list[SearchHit]] | None = None, fail_times: int = 0) -> None:
        self.results = dict(results or {})
        self.fail_times = fail_times
        self.queries: list[str] = []
        self.recent_flags: list[bool] = []
        self._lock = threading.Lock()

    def add(self, query: str, *urls: str) -> None:
        self.results[query] = [SearchHit(url=u, title=f"Title of {u}", rank=i) for i, u in enumerate(urls, 1)]

    def search(self, query: str, max_results: int, recent: bool = False) -> list[SearchHit]:
        with self._lock:
            self.queries.append(query)
            self.recent_flags.append(recent)
            if self.fail_times > 0:
                self.fail_times -= 1
                raise SearchUnavailable()
        return list(self.results.get(query, []))[:max_results]


class FakeFetcher:
    def __init__(self, pages: dict[str, PageResult] | None = None) -> None:
        self.pages = dict(pages or {})
        self.fetched: list[str] = []
        self._lock = threading.Lock()

    def add(self, url: str, text: str = "", status: str = "ok", title: str = "", published: str | None = None) -> None:
        self.pages[url] = PageResult(
            url=url,
            final_url=url,
            status=status,  # type: ignore[arg-type]
            http_status=200 if status == "ok" else None,
            title=title or f"Page {url.rsplit('/', 1)[-1]}",
            text=text if status == "ok" else "",
            published=published,
            content_hash=hashlib.sha256(text.encode()).hexdigest() if status == "ok" else "",
            reason="" if status == "ok" else status,
        )

    def add_fixture(self, url: str, filename: str, **kwargs: Any) -> None:
        self.add(url, fixture_text(filename), **kwargs)

    def fetch(self, url: str) -> PageResult:
        with self._lock:
            self.fetched.append(url)
        return self.pages.get(url) or PageResult(url=url, final_url=url, status="http_error", http_status=404)


def fixture_text(filename: str) -> str:
    """The paragraphs of a fixture page as plain text (blank-line separated); .txt files as they are."""
    raw = (FIXTURES / filename).read_text(encoding="utf-8")
    if filename.endswith(".txt"):
        return raw.strip()
    raw = re.sub(r"<(script|style)\b.*?</\1>", "", raw, flags=re.S | re.I)
    blocks = re.findall(r"<(p|h1|h2|li|td|th)\b[^>]*>(.*?)</\1>", raw, flags=re.S | re.I)
    return "\n\n".join(" ".join(re.sub(r"<[^>]+>", "", body).split()) for _, body in blocks).strip()


class FakeClock:
    """monotonic() and time() advance only through sleep() or advance()."""

    def __init__(self, start: datetime | None = None) -> None:
        self._mono = 1000.0
        self._start = start or datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        self.slept: list[float] = []
        self._lock = threading.Lock()

    def monotonic(self) -> float:
        return self._mono

    def time(self) -> float:
        return self.now().timestamp()

    def now(self) -> datetime:
        return self._start + timedelta(seconds=self._mono - 1000.0)

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.slept.append(seconds)
            self._mono += max(seconds, 0)

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._mono += seconds
