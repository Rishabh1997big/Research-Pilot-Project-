"""Task T10: failures while answering become a friendly message with a code and a ref, never raw error text."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.chatbot import errors
from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.deps import Components, get_components
from app.chatbot.errors import RetrievalError, classify_exception, friendly_message
from app.chatbot.kb.schema import parse_report
from app.chatbot.models import EngineResult, Message
from tests.chatbot.fakes import FakeChatModel, StaticRetriever, make_chunk

SECRET = "secret detail: sk-live-123 prompt text"


# Stand-ins named like the real provider errors (classification looks at names and status codes only).
class RateLimitError(Exception): ...


class APITimeoutError(Exception): ...


class AuthenticationError(Exception): ...


class APIConnectionError(Exception): ...


class ServiceOverloaded(Exception):
    status_code = 529


class HttpFailure(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(SECRET)
        self.response = type("Response", (), {"status_code": status})()


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (RateLimitError(SECRET), errors.E_LLM_RATE_LIMIT),
        (HttpFailure(429), errors.E_LLM_RATE_LIMIT),
        (APITimeoutError(SECRET), errors.E_LLM_TIMEOUT),
        (TimeoutError(SECRET), errors.E_LLM_TIMEOUT),
        (HttpFailure(504), errors.E_LLM_TIMEOUT),
        (AuthenticationError(SECRET), errors.E_LLM_AUTH),
        (HttpFailure(401), errors.E_LLM_AUTH),
        (HttpFailure(403), errors.E_LLM_AUTH),
        (APIConnectionError(SECRET), errors.E_LLM_UNAVAILABLE),
        (ServiceOverloaded(SECRET), errors.E_LLM_UNAVAILABLE),
        (HttpFailure(503), errors.E_LLM_UNAVAILABLE),
        (RetrievalError(SECRET), errors.E_RETRIEVAL),
        (type("ChromaError", (Exception,), {})(SECRET), errors.E_STORE),
        (type("OperationalError", (Exception,), {})(SECRET), errors.E_STORE),
        (RuntimeError(SECRET), errors.E_INTERNAL),
        (ValueError(SECRET), errors.E_INTERNAL),
        (HttpFailure(500), errors.E_LLM_UNAVAILABLE),  # a provider-side server error (Gemini answers 500 when it fails)
    ],
)
def test_classification_and_a_message_with_nothing_from_the_exception(exc: Exception, code: str) -> None:
    got_code, message = classify_exception(exc)
    assert got_code == code and message == errors.MESSAGES[code]
    text = friendly_message(exc, "abc12345")
    assert text == f"{message} (code {code}, ref abc12345)"
    for forbidden in (SECRET, "secret", "sk-live", type(exc).__name__, "Traceback"):
        assert forbidden not in text


def test_refs_are_short_and_unique() -> None:
    refs = {errors.new_ref() for _ in range(200)}
    assert len(refs) == 200 and all(re.fullmatch(r"[0-9a-f]{8}", r) for r in refs)


# --------------------------------------------------------------------------- through the real API


def _use(client: TestClient, engine: Any) -> None:
    client.app.dependency_overrides[get_components] = lambda: Components(engine=engine)  # type: ignore[attr-defined]


def _session(client: TestClient) -> str:
    return str(client.post("/api/sessions", json={"title": "t"}).json()["id"])


def _stream(client: TestClient, sid: str, content: str = "hello") -> list[dict[str, Any]]:
    with client.stream("POST", f"/api/sessions/{sid}/messages/stream", json={"content": content}) as response:
        assert response.status_code == 200
        return [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]


class FailingLLM(FakeChatModel):
    """A chat model whose provider call fails the way the real ones do."""

    failure: Any = None

    def _generate(self, messages: list[Any], *args: Any, **kwargs: Any) -> Any:
        raise self.failure


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (RateLimitError(SECRET), errors.E_LLM_RATE_LIMIT),
        (APITimeoutError(SECRET), errors.E_LLM_TIMEOUT),
        (AuthenticationError(SECRET), errors.E_LLM_AUTH),
        (RuntimeError(SECRET), errors.E_INTERNAL),
    ],
)
def test_a_failing_ai_service_gives_a_friendly_saved_message(
    client: TestClient, caplog: pytest.LogCaptureFixture, failure: Exception, code: str
) -> None:
    _use(client, LangGraphEngine(FailingLLM(failure=failure), None, []))
    sid = _session(client)
    with caplog.at_level(logging.ERROR):
        reply = client.post(f"/api/sessions/{sid}/messages", json={"content": "hello"}).json()
    content = reply["assistant_message"]["content"]
    assert f"code {code}" in content
    for forbidden in (SECRET, "secret", type(failure).__name__, "Engine error"):
        assert forbidden not in content
    match = re.search(r"ref ([0-9a-f]{8})", content)
    assert match and match.group(1) in caplog.text, "the log line with the details carries the same ref"
    assert len(client.get(f"/api/sessions/{sid}").json()["messages"]) == 2, "question and friendly answer are saved"


def test_the_streaming_path_is_friendly_too(client: TestClient) -> None:
    _use(client, LangGraphEngine(FailingLLM(failure=RateLimitError(SECRET)), None, []))
    events = _stream(client, _session(client))
    assert events[-1]["type"] == "done" and f"code {errors.E_LLM_RATE_LIMIT}" in events[-1]["message"]["content"]
    assert SECRET not in json.dumps(events) and "RateLimitError" not in json.dumps(events)


def test_a_failure_after_some_tokens_resets_the_text_and_shows_the_friendly_message(client: TestClient) -> None:
    class Dies:
        graph: Any = None

        def invoke(self, message: str, history: list[Message], session_id: str) -> EngineResult:
            raise RuntimeError("not used")

        def stream(self, message: str, history: list[Message], session_id: str) -> Iterator[dict[str, Any]]:
            yield {"type": "token", "text": "Partial ans"}
            raise APIConnectionError(SECRET)

    _use(client, Dies())
    sid = _session(client)
    events = _stream(client, sid)
    types = [e["type"] for e in events]
    assert types[0] == "token" and "reset" in types and types[-1] == "done"
    assert f"code {errors.E_LLM_UNAVAILABLE}" in events[-1]["message"]["content"]
    assert SECRET not in json.dumps(events)
    saved = client.get(f"/api/sessions/{sid}").json()["messages"]
    assert len(saved) == 2 and "Partial" not in saved[1]["content"]


class BrokenSearch:
    def retrieve(self, query: str, k: int | None = None, filters: dict[str, str] | None = None) -> Any:
        raise RuntimeError(SECRET)


class StoreWithChunks:
    """Only answers count(): enough for 'the report is in the knowledge base'."""

    def count(self, filters: dict[str, str] | None = None) -> int:
        return 3


@pytest.mark.parametrize("with_report", [False, True])
def test_a_failing_search_gives_the_retrieval_message(client: TestClient, with_report: bool) -> None:
    components = Components(engine=LangGraphEngine(FakeChatModel(reply="x"), BrokenSearch(), []))
    body: dict[str, Any] = {"title": "t"}
    if with_report:
        report = {
            "report_id": "r1", "title": "R", "sources": [{"id": 1, "url": "https://example.com"}],
            "sections": [{"section_id": "s1", "index": 1, "title": "S", "text": "x [1]"}],
        }
        client.app.state.report_registry.save(parse_report(report))  # type: ignore[attr-defined]
        components.store = StoreWithChunks()  # type: ignore[assignment]
        body["report_id"] = "r1"
    client.app.dependency_overrides[get_components] = lambda: components  # type: ignore[attr-defined]
    sid = str(client.post("/api/sessions", json=body).json()["id"])
    reply = client.post(f"/api/sessions/{sid}/messages", json={"content": "What is in the report?"}).json()
    content = reply["assistant_message"]["content"]
    assert f"code {errors.E_RETRIEVAL}" in content and "Searching the report failed" in content
    assert SECRET not in content and "RuntimeError" not in content


def test_a_working_engine_is_unaffected(client: TestClient) -> None:
    chunk = make_chunk("Leave is 24 days.", source="leave.md")
    _use(client, LangGraphEngine(FakeChatModel(reply="24 days."), StaticRetriever([chunk]), []))
    reply = client.post(f"/api/sessions/{_session(client)}/messages", json={"content": "How much leave?"}).json()
    assert reply["assistant_message"]["content"] == "24 days."
    assert "code E_" not in reply["assistant_message"]["content"]


def test_a_failing_approval_does_not_leak_the_error_text(client: TestClient) -> None:
    class Pausable:
        graph: Any = None

        def invoke(self, message: str, history: list[Message], session_id: str) -> EngineResult:
            return EngineResult(answer="x")

        def pending(self, approval_id: str) -> Any:
            return type("Pending", (), {"question": "q"})()

        def resume(self, approval_id: str, approved: bool, session_id: str) -> Any:
            raise RateLimitError(SECRET)

    _use(client, Pausable())
    sid = _session(client)
    reply = client.post(f"/api/sessions/{sid}/approvals/{sid}:1", json={"approved": True})
    assert reply.status_code == 502
    detail = reply.json()["detail"]
    assert detail["code"] == errors.E_LLM_RATE_LIMIT and "ref " in detail["message"]
    assert SECRET not in reply.text and "RateLimitError" not in reply.text
