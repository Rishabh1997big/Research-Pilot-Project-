"""Task T11 (rest): the API key, the rate limit, and replacing one section of a saved report over HTTP."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.chatbot.chat.engine import LangGraphEngine
from app.chatbot.config import PROJECT_ROOT
from app.chatbot.deps import Components, get_components
from app.chatbot.security import WINDOW_SECONDS, RateLimiter
from app.chatbot.vectordb.chunking import get_chunker
from app.chatbot.vectordb.store import JsonVectorStore
from tests.chatbot.fakes import FakeChatModel, HashEmbedder, StaticRetriever

SAMPLE = json.loads((PROJECT_ROOT / "eval" / "fixtures" / "reports" / "synthetic-ev-2w.json").read_text("utf-8"))
RID = SAMPLE["report_id"]


@pytest.fixture()
def store(tmp_path: Path) -> JsonVectorStore:
    return JsonVectorStore(tmp_path / "vectors")


@pytest.fixture()
def api(client: TestClient, store: JsonVectorStore) -> TestClient:
    components = Components(
        engine=LangGraphEngine(FakeChatModel(reply="ok"), StaticRetriever([]), []),
        chunker=get_chunker("recursive", 800, 0), embedder=HashEmbedder(), store=store,
    )
    client.app.dependency_overrides[get_components] = lambda: components  # type: ignore[attr-defined]
    return client


# --------------------------------------------------------------------------- API key


def test_without_an_api_key_set_everything_is_open(api: TestClient) -> None:
    assert api.get("/api/reports").status_code == 200


def test_with_an_api_key_set_every_chatbot_route_needs_it(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_KEY", "s3cret")
    for method, path in [("get", "/api/reports"), ("get", "/api/sessions"), ("post", "/api/sessions"),
                         ("put", f"/api/reports/{RID}"), ("get", "/api/documents")]:
        reply = getattr(api, method)(path)
        assert reply.status_code == 401, path
        assert reply.json()["detail"]["code"] == "E_UNAUTHORIZED" and "s3cret" not in reply.text
    assert api.get("/api/reports", headers={"X-API-Key": "wrong"}).status_code == 401
    assert api.get("/api/reports", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert api.put(f"/api/reports/{RID}", json=SAMPLE, headers={"X-API-Key": "s3cret"}).status_code == 201


# --------------------------------------------------------------------------- rate limit


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_the_limiter_counts_per_client_and_forgets_after_a_minute() -> None:
    clock = Clock()
    limiter = RateLimiter(clock)
    assert [limiter.check("a", 2) for _ in range(2)] == [0.0, 0.0]
    wait = limiter.check("a", 2)
    assert 0 < wait <= WINDOW_SECONDS
    assert limiter.check("b", 2) == 0.0, "another client has its own allowance"
    clock.now += WINDOW_SECONDS + 1
    assert limiter.check("a", 2) == 0.0, "the window has passed"
    assert limiter.check("a", 0) == 0.0, "0 means no limit"


def test_messages_are_limited_and_get_retry_after(api: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "2")
    sid = api.post("/api/sessions", json={"title": "t"}).json()["id"]
    codes = [api.post(f"/api/sessions/{sid}/messages", json={"content": "hello"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    blocked = api.post(f"/api/sessions/{sid}/messages", json={"content": "hello"})
    assert blocked.json()["detail"]["code"] == "E_RATE_LIMITED" and int(blocked.headers["Retry-After"]) >= 1
    assert api.get("/api/reports").status_code == 200, "reading is never limited"
    assert api.post(f"/api/sessions/{sid}/messages/stream", json={"content": "x"}).status_code == 429
    assert api.put(f"/api/reports/{RID}", json=SAMPLE).status_code == 429


def test_a_made_up_api_key_header_does_not_reset_the_allowance(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # API_KEY is not set, so the header proves nothing: every request counts against the caller's address
    # (before the audit fix a new random header gave a fresh allowance every time: no limit at all)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1")
    sid = api.post("/api/sessions", json={"title": "t"}).json()["id"]
    url = f"/api/sessions/{sid}/messages"
    assert api.post(url, json={"content": "a"}, headers={"X-API-Key": "one"}).status_code == 200
    assert api.post(url, json={"content": "a"}, headers={"X-API-Key": "two"}).status_code == 429
    assert api.post(url, json={"content": "a"}, headers={"X-API-Key": "three"}).status_code == 429


@pytest.mark.parametrize("value", ["", "0", "-5", "abc"])
def test_no_limit_when_unset_zero_negative_or_not_a_number(
    api: TestClient, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", value)
    sid = api.post("/api/sessions", json={"title": "t"}).json()["id"]
    codes = {api.post(f"/api/sessions/{sid}/messages", json={"content": "hello"}).status_code for _ in range(4)}
    assert codes == {200}


# --------------------------------------------------------------------------- one section over HTTP


def _chunks(store: JsonVectorStore, section_id: str) -> dict[str, str]:
    return {c.id: c.text for c in store.all_chunks({"report_id": RID, "section_id": section_id})}


def _new_section(section_id: str = "s3", text: str = "The subsidy was raised to 20,000 rupees [3].") -> dict[str, Any]:
    section = next(s for s in SAMPLE["sections"] if s["section_id"] == "s3")
    return {**section, "section_id": section_id, "text": text}


def test_replacing_one_section_leaves_the_others_untouched(api: TestClient, store: JsonVectorStore) -> None:
    assert api.put(f"/api/reports/{RID}", json=SAMPLE).status_code == 201
    others = {sid: _chunks(store, sid) for sid in ("s1", "s2", "s4", "s5")}
    reply = api.put(
        f"/api/reports/{RID}/sections/s3", json={"section": _new_section(), "sources": SAMPLE["sources"]}
    )
    assert reply.status_code == 200, reply.text
    assert list(_chunks(store, "s3").values()) == ["The subsidy was raised to 20,000 rupees [3]."]
    assert {sid: _chunks(store, sid) for sid in others} == others
    status = reply.json()
    assert status["section_count"] == 5 and status["chunk_count"] == store.count({"report_id": RID})


def test_a_new_section_is_added_at_the_end(api: TestClient, store: JsonVectorStore) -> None:
    api.put(f"/api/reports/{RID}", json=SAMPLE)
    section = {**_new_section("s6", "A new topic [1]."), "index": 6, "title": "A new topic"}
    reply = api.put(f"/api/reports/{RID}/sections/s6", json={"section": section, "sources": SAMPLE["sources"]})
    assert reply.status_code == 200 and reply.json()["section_count"] == 6
    assert list(_chunks(store, "s6").values()) == ["A new topic [1]."]


def test_new_sources_can_come_with_the_section(api: TestClient, store: JsonVectorStore) -> None:
    api.put(f"/api/reports/{RID}", json=SAMPLE)
    sources = [*SAMPLE["sources"], {"id": 6, "url": "https://example.org/new", "title": "New", "status": "verified"}]
    reply = api.put(
        f"/api/reports/{RID}/sections/s3",
        json={"section": _new_section(text="Brand new fact [6]."), "sources": sources},
    )
    assert reply.status_code == 200
    chunk = store.all_chunks({"report_id": RID, "section_id": "s3"})[0]
    assert chunk.metadata["source_urls"] == ["https://example.org/new"]


def test_bad_section_requests_change_nothing(api: TestClient, store: JsonVectorStore) -> None:
    api.put(f"/api/reports/{RID}", json=SAMPLE)
    before = {sid: _chunks(store, sid) for sid in ("s1", "s2", "s3", "s4", "s5")}
    url = f"/api/reports/{RID}/sections/s3"
    body = {"section": _new_section(), "sources": SAMPLE["sources"]}

    assert api.put("/api/reports/missing/sections/s3", json=body).status_code == 404
    mismatch = api.put(f"/api/reports/{RID}/sections/s2", json=body)
    assert mismatch.status_code == 400 and mismatch.json()["detail"]["code"] == "E_INVALID_INPUT"
    empty = api.put(url, json={"section": _new_section(text="  "), "sources": SAMPLE["sources"]})
    assert empty.status_code == 422 and "empty text" in empty.json()["detail"]["message"]
    huge = api.put(url, json={"section": _new_section(text="x" * 60_001), "sources": SAMPLE["sources"]})
    assert huge.status_code == 413
    bad_source = copy.deepcopy(SAMPLE["sources"])
    bad_source[0]["url"] = "ftp://nope"
    assert api.put(url, json={"section": _new_section(), "sources": bad_source}).status_code == 422
    assert api.put(url, json={"section": "not an object", "sources": []}).status_code == 422

    assert {sid: _chunks(store, sid) for sid in before} == before, "nothing was changed by any of them"


def test_a_failing_embedder_leaves_the_old_section(api: TestClient, store: JsonVectorStore) -> None:
    api.put(f"/api/reports/{RID}", json=SAMPLE)
    before = _chunks(store, "s3")

    class Down(HashEmbedder):
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("embedding service down")

    api.app.dependency_overrides[get_components] = lambda: Components(  # type: ignore[attr-defined]
        engine=LangGraphEngine(FakeChatModel(), None, []), chunker=get_chunker("recursive", 800, 0),
        embedder=Down(), store=store,
    )
    reply = api.put(f"/api/reports/{RID}/sections/s3", json={"section": _new_section(), "sources": SAMPLE["sources"]})
    assert reply.status_code == 503 and reply.json()["detail"]["code"] == "E_STORE"
    assert "embedding service down" not in reply.text and _chunks(store, "s3") == before
