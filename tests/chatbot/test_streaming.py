"""M9 — streaming: the engine yields tokens, and the API sends them as Server-Sent Events."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from app.chatbot.chat.engine import LangGraphEngine, PlaceholderEngine
from app.chatbot.deps import Components, get_components
from app.chatbot.models import EngineResult
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel, StaticRetriever, make_chunk


def _events(response_text: str) -> list[dict[str, Any]]:
    """Parse an SSE body: every event is a `data: {json}` line followed by a blank line."""
    return [json.loads(block[len("data: ") :]) for block in response_text.strip().split("\n\n") if block]


def _use_engine(client: TestClient, engine: Any) -> None:
    client.app.dependency_overrides[get_components] = lambda: Components(engine=engine)  # type: ignore[attr-defined]


def _new_session(client: TestClient) -> str:
    return str(client.post("/api/sessions", json={}).json()["id"])


def test_engine_stream_ends_with_the_same_result_as_invoke() -> None:
    chunk = make_chunk("The plant is called Fernando.", source="plants.md")
    engine = LangGraphEngine(FakeChatModel(reply="Fernando"), StaticRetriever([chunk]), [])
    events = list(engine.stream("What is the plant called?", [], "s1"))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Fernando"
    assert events[-1]["type"] == "result"
    result: EngineResult = events[-1]["result"]
    assert result == engine.invoke("What is the plant called?", [], "s1")
    assert [s.source for s in result.sources] == ["plants.md"]


def test_api_streams_tokens_then_done_and_saves_the_turn(client: TestClient) -> None:
    _use_engine(client, LangGraphEngine(FakeChatModel(reply="Hello there"), None, []))
    sid = _new_session(client)
    response = client.post(f"/api/sessions/{sid}/messages/stream", json={"content": "hi"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _events(response.text)
    assert events[-1]["type"] == "done" and events[-1]["message"]["content"] == "Hello there"
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Hello there"
    saved = client.get(f"/api/sessions/{sid}").json()["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [("user", "hi"), ("assistant", "Hello there")]


def test_done_event_carries_sources(client: TestClient) -> None:
    chunk = make_chunk("Leave is 24 days.", source="leave.md")
    _use_engine(client, LangGraphEngine(FakeChatModel(reply="24"), StaticRetriever([chunk]), []))
    sid = _new_session(client)
    done = _events(client.post(f"/api/sessions/{sid}/messages/stream", json={"content": "leave?"}).text)[-1]
    assert [s["source"] for s in done["message"]["sources"]] == ["leave.md"]


def test_engine_without_stream_still_works(client: TestClient) -> None:
    _use_engine(client, PlaceholderEngine())
    sid = _new_session(client)
    events = _events(client.post(f"/api/sessions/{sid}/messages/stream", json={"content": "hi"}).text)
    assert events[0]["type"] == "token" and events[-1]["type"] == "done"
    assert events[-1]["message"]["content"] == events[0]["text"]


def test_engine_error_becomes_a_saved_error_message(client: TestClient) -> None:
    class Broken:
        graph = None

        def invoke(self, message: str, history: list[Any], session_id: str) -> EngineResult:
            raise RuntimeError("boom")

    _use_engine(client, Broken())
    sid = _new_session(client)
    events = _events(client.post(f"/api/sessions/{sid}/messages/stream", json={"content": "hi"}).text)
    content = events[-1]["message"]["content"]
    assert events[-1]["type"] == "done" and "code E_INTERNAL" in content and "ref " in content
    assert "RuntimeError" not in content and "boom" not in content, "no exception name or text reaches the chat"
    assert len(client.get(f"/api/sessions/{sid}").json()["messages"]) == 2


def test_tool_loop_streams_only_the_final_answer(client: TestClient) -> None:
    from app.chatbot.tools import get_tools

    llm = FakeChatModel(reply="DONE", tool_name="calculator", tool_args={"expression": "6 * 7"})
    _use_engine(client, LangGraphEngine(llm, None, get_tools()))
    sid = _new_session(client)
    events = _events(client.post(f"/api/sessions/{sid}/messages/stream", json={"content": f"{TOOL_TRIGGER} 6*7?"}).text)
    assert events[-1]["message"]["content"] == "DONE | tool said: 42"


def test_stream_unknown_session_is_404(client: TestClient) -> None:
    assert client.post("/api/sessions/nope/messages/stream", json={"content": "x"}).status_code == 404


def test_closing_the_stream_early_still_saves_the_question_and_the_partial_answer(tmp_path: Any) -> None:
    from app.chatbot.services import stream_chat_turn
    from app.chatbot.storage.json_store import SessionStore

    store = SessionStore(tmp_path)
    session_id = store.create().id
    engine = LangGraphEngine(FakeChatModel(reply="A long answer"), None, [])
    stream = stream_chat_turn(store, engine, session_id, "Tell me something")
    assert next(stream)["type"] == "token"
    stream.close()  # the browser tab was closed in the middle of the answer
    saved = store.get(session_id).messages
    assert [m.role for m in saved] == ["user", "assistant"]
    assert saved[0].content == "Tell me something"
    assert saved[1].content.startswith("A long answer") and "stopped" in saved[1].content


def test_a_normal_stream_saves_the_turn_exactly_once(tmp_path: Any) -> None:
    from app.chatbot.services import stream_chat_turn
    from app.chatbot.storage.json_store import SessionStore

    store = SessionStore(tmp_path)
    session_id = store.create().id
    engine = LangGraphEngine(FakeChatModel(reply="Done"), None, [])
    list(stream_chat_turn(store, engine, session_id, "Hi"))
    assert len(store.get(session_id).messages) == 2


def test_a_blocked_streamed_message_tells_the_page_the_redacted_text_to_show(client: TestClient) -> None:
    _use_engine(client, LangGraphEngine(FakeChatModel(reply="never used"), None, []))
    sid = _new_session(client)
    question = "My PAN is ABCDE1234F, check my leave"
    response = client.post(f"/api/sessions/{sid}/messages/stream", json={"content": question})
    done = _events(response.text)[-1]
    assert done["type"] == "done"
    assert done["user_content"] == "My PAN is [PAN removed], check my leave"
    saved = client.get(f"/api/sessions/{sid}").json()["messages"]
    assert saved[0]["content"] == done["user_content"]
    assert "ABCDE1234F" not in response.text
