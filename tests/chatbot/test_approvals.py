"""Human in the loop: a listed tool pauses the answer until a person approves or denies it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import BaseMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver

from app.chatbot.chat.approvals import DENIED_ANSWER, describe, needs_approval
from app.chatbot.chat.checkpoints import build_checkpointer
from app.chatbot.chat.engine import LangGraphEngine, PlaceholderEngine, get_engine
from app.chatbot.config import Settings, get_settings
from app.chatbot.deps import Components, get_components
from app.chatbot.models import PendingApproval, ToolRequest
from app.chatbot.tools import get_tools
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel

ASK = f"{TOOL_TRIGGER} what is 6 * 7?"


def _llm(tool: str = "calculator", args: dict[str, Any] | None = None) -> FakeChatModel:
    return FakeChatModel(reply="DONE", tool_name=tool, tool_args=args or {"expression": "6 * 7"})


def _engine(
    llm: FakeChatModel | None = None,
    saver: BaseCheckpointSaver[Any] | None = None,
    approve: tuple[str, ...] = ("calculator",),
) -> LangGraphEngine:
    return LangGraphEngine(llm or _llm(), None, get_tools(), checkpointer=saver, tool_approval=approve)


def _threads(saver: BaseCheckpointSaver[Any]) -> set[str]:
    return {str(c.config["configurable"]["thread_id"]) for c in saver.list(None)}


def _settings(tmp_path: Path, **extra: Any) -> Settings:
    return Settings(
        data_dir=tmp_path, sessions_dir=tmp_path, documents_dir=tmp_path, vector_dir=tmp_path,
        checkpoint_db=tmp_path / "cp.sqlite", **extra,
    )  # fmt: skip


# ---- off means the classic engine --------------------------------------------------------------------------------


def test_with_no_approvals_the_graph_has_no_approve_step_and_no_saver() -> None:
    engine = LangGraphEngine(_llm(), None, get_tools())
    assert "approve" not in engine.graph.get_graph().nodes and engine.checkpointer is None
    assert engine.invoke(ASK, [], "chat-1").answer == "DONE | tool said: 42"  # the tool simply runs, as always


def test_approvals_without_tools_do_nothing() -> None:
    engine = LangGraphEngine(_llm(), None, [], tool_approval=("calculator",))
    assert "approve" not in engine.graph.get_graph().nodes and engine.checkpointer is None


def test_get_engine_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOOL_APPROVAL", "calculator")
    get_settings.cache_clear()
    try:
        engine = get_engine(llm=_llm(), retriever=None, tools=get_tools())
        assert not engine.approval_names  # type: ignore[attr-defined]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_the_setting_is_a_list_of_names(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.chatbot.config import load_settings

    monkeypatch.setenv("TOOL_APPROVAL", " calculator , current_datetime ,, ")
    assert load_settings().tool_approval == ("calculator", "current_datetime")
    monkeypatch.setenv("TOOL_APPROVAL", "")
    assert load_settings().tool_approval == ()


def test_approvals_switch_checkpoints_on_in_memory_when_they_are_off(tmp_path: Path) -> None:
    assert build_checkpointer(_settings(tmp_path)) is None
    assert isinstance(build_checkpointer(_settings(tmp_path, tool_approval=("calculator",))), MemorySaver)
    assert not (tmp_path / "cp.sqlite").exists()


def test_an_engine_with_approvals_and_no_saver_makes_its_own() -> None:
    engine = _engine(saver=None)
    assert isinstance(engine.checkpointer, MemorySaver)


# ---- pause, approve, deny ----------------------------------------------------------------------------------------


def test_a_listed_tool_pauses_the_answer_without_running() -> None:
    llm, saver = _llm(), MemorySaver()
    engine = _engine(llm, saver)
    result = engine.invoke(ASK, [], "chat-1")
    pending = result.pending
    assert pending is not None and pending.approval_id.startswith("chat-1:")
    assert [(t.name, t.args) for t in pending.tool_calls] == [("calculator", {"expression": "6 * 7"})]
    assert pending.question == ASK
    assert (
        result.answer.startswith("I need your approval") and "calculator" in result.answer and "6 * 7" in result.answer
    )
    assert len(llm.calls) == 1 and "42" not in llm.prompt_text()  # the tool has NOT run
    assert _threads(saver) == {pending.approval_id}  # the paused answer is kept


def test_approving_runs_the_tool_and_finishes_the_answer() -> None:
    llm, saver = _llm(), MemorySaver()
    engine = _engine(llm, saver)
    pending = engine.invoke(ASK, [], "chat-1").pending
    assert pending is not None
    assert engine.pending(pending.approval_id) == pending
    result = engine.resume(pending.approval_id, True, "chat-1")
    assert result.pending is None and result.answer == "DONE | tool said: 42"
    assert len(llm.calls) == 2
    assert _threads(saver) == set() and engine.pending(pending.approval_id) is None  # finished: cleaned up


def test_denying_skips_the_tool_and_ends_with_a_fixed_message() -> None:
    llm, saver = _llm(), MemorySaver()
    engine = _engine(llm, saver)
    pending = engine.invoke(ASK, [], "chat-1").pending
    assert pending is not None
    result = engine.resume(pending.approval_id, False, "chat-1")
    assert result.pending is None and result.answer == DENIED_ANSWER and "42" not in result.answer
    assert len(llm.calls) == 1  # the AI is not called again after a denial
    assert _threads(saver) == set()


def test_a_tool_that_is_not_listed_runs_without_a_pause() -> None:
    llm = _llm("current_datetime", {})
    result = _engine(llm, MemorySaver(), approve=("calculator",)).invoke(ASK, [], "chat-1")
    assert result.pending is None and result.answer.startswith("DONE | tool said: 20")  # the year, straight away


def test_a_decision_can_only_be_made_once() -> None:
    engine = _engine(saver=MemorySaver())
    pending = engine.invoke(ASK, [], "chat-1").pending
    assert pending is not None
    engine.resume(pending.approval_id, True, "chat-1")
    assert engine.pending(pending.approval_id) is None


def test_resuming_without_approvals_switched_on_is_an_error() -> None:
    engine = LangGraphEngine(_llm(), None, get_tools())
    with pytest.raises(RuntimeError, match="not switched on"):
        engine.resume("chat-1:abc", True, "chat-1")
    assert engine.pending("chat-1:abc") is None


def test_only_this_chats_waiting_answers_are_listed() -> None:
    engine = _engine(saver=MemorySaver())
    mine = engine.invoke(ASK, [], "chat-1").pending
    other = engine.invoke(ASK, [], "chat-10").pending
    assert mine is not None and other is not None
    assert [p.approval_id for p in engine.pending_for_session("chat-1")] == [mine.approval_id]  # chat-10 is not chat-1
    engine.resume(mine.approval_id, True, "chat-1")
    assert engine.pending_for_session("chat-1") == []


def test_a_waiting_answer_survives_a_restart(tmp_path: Path) -> None:
    first = build_checkpointer(_settings(tmp_path, checkpointing="sqlite"))
    assert first is not None
    pending = _engine(saver=first).invoke(ASK, [], "chat-1").pending
    assert pending is not None
    second = build_checkpointer(_settings(tmp_path, checkpointing="sqlite"))  # a new server process, same file
    restarted = _engine(saver=second)
    assert restarted.pending(pending.approval_id) == pending
    assert restarted.resume(pending.approval_id, True, "chat-1").answer == "DONE | tool said: 42"


def test_the_pause_streams_an_approval_event_and_resumes() -> None:
    engine = _engine(saver=MemorySaver())
    events = list(engine.stream(ASK, [], "chat-1"))
    kinds = [e["type"] for e in events]
    assert kinds[-2:] == ["approval_required", "result"] and "done" not in kinds
    pending = events[-1]["result"].pending
    assert pending is not None and events[-2]["pending"]["approval_id"] == pending.approval_id
    assert engine.resume(pending.approval_id, True, "chat-1").answer == "DONE | tool said: 42"


def test_a_normal_streamed_answer_is_unchanged_by_approvals() -> None:
    engine = _engine(FakeChatModel(reply="hello"), MemorySaver())
    events = list(engine.stream("hi", [], "chat-1"))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "hello" and events[-1]["type"] == "result"
    assert events[-1]["result"].pending is None


def test_approvals_work_together_with_routing_and_checkpoints() -> None:
    from tests.chatbot.fakes import StaticRetriever, make_chunk

    engine = LangGraphEngine(
        _llm(), StaticRetriever([make_chunk("Leave is 24 days.")]), get_tools(),
        router=True, tool_approval=("calculator",), checkpointer=MemorySaver(),
    )  # fmt: skip
    # The test model asks for its tool when a user message contains the trigger, so put it in an earlier message.
    from app.chatbot.models import Message

    history = [Message(role="user", content=f"{TOOL_TRIGGER} hi"), Message(role="assistant", content="Hello!")]
    pending = engine.invoke("what is 6 * 7?", history, "chat-1").pending
    assert pending is not None and engine.resume(pending.approval_id, True, "chat-1").answer.endswith("42")


def test_helpers() -> None:
    msg = _llm()._generate  # noqa: F841 - only checking the helpers below
    from langchain_core.messages import AIMessage

    asking = AIMessage(content="", tool_calls=[{"name": "calculator", "args": {}, "id": "1"}])
    assert needs_approval(asking, ["calculator"]) and not needs_approval(asking, ["other"])
    assert not needs_approval(AIMessage(content="hi"), ["calculator"])
    text = describe(
        PendingApproval(
            approval_id="a:1", question="q", tool_calls=[ToolRequest(name="calculator", args={"expression": "1+1"})]
        )
    )
    assert "calculator(expression='1+1')" in text and "approval" in text


# ---- the service and the API -------------------------------------------------------------------------------------


def _use(client: TestClient, engine: Any, saver: Any = None) -> None:
    client.app.dependency_overrides[get_components] = lambda: Components(engine=engine, checkpointer=saver)  # type: ignore[attr-defined]


def _session(client: TestClient) -> str:
    return str(client.post("/api/sessions", json={}).json()["id"])


def _messages(client: TestClient, session_id: str) -> list[dict[str, Any]]:
    return list(client.get(f"/api/sessions/{session_id}").json()["messages"])


def test_api_pauses_then_approves_and_only_then_saves_the_turn(client: TestClient) -> None:
    saver = MemorySaver()
    _use(client, _engine(saver=saver), saver)
    sid = _session(client)
    turn = client.post(f"/api/sessions/{sid}/messages", json={"content": ASK}).json()
    assert turn["pending"]["tool_calls"][0]["name"] == "calculator"
    assert turn["assistant_message"]["content"].startswith("I need your approval")
    assert _messages(client, sid) == []  # nothing is saved while the answer is paused
    approval_id = turn["pending"]["approval_id"]
    assert [p["approval_id"] for p in client.get(f"/api/sessions/{sid}/approvals").json()] == [approval_id]
    done = client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": True})
    assert done.status_code == 200 and done.json()["pending"] is None
    assert done.json()["assistant_message"]["content"] == "DONE | tool said: 42"
    assert [(m["role"], m["content"]) for m in _messages(client, sid)] == [
        ("user", ASK),
        ("assistant", "DONE | tool said: 42"),
    ]
    assert client.get(f"/api/sessions/{sid}/approvals").json() == []
    assert client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": True}).status_code == 404


def test_api_deny_saves_the_declined_answer(client: TestClient) -> None:
    saver = MemorySaver()
    _use(client, _engine(saver=saver), saver)
    sid = _session(client)
    approval_id = client.post(f"/api/sessions/{sid}/messages", json={"content": ASK}).json()["pending"]["approval_id"]
    done = client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": False}).json()
    assert done["assistant_message"]["content"] == DENIED_ANSWER
    assert len(_messages(client, sid)) == 2


def test_api_one_chat_cannot_decide_another_chats_answer(client: TestClient) -> None:
    saver = MemorySaver()
    _use(client, _engine(saver=saver), saver)
    first, second = _session(client), _session(client)
    approval_id = client.post(f"/api/sessions/{first}/messages", json={"content": ASK}).json()["pending"]["approval_id"]
    assert client.post(f"/api/sessions/{second}/approvals/{approval_id}", json={"approved": True}).status_code == 404
    assert client.get(f"/api/sessions/{second}/approvals").json() == []
    assert client.post(f"/api/sessions/{first}/approvals/{approval_id}", json={"approved": True}).status_code == 200


def test_api_unknown_chat_or_approval_is_404(client: TestClient) -> None:
    _use(client, _engine(saver=MemorySaver()))
    sid = _session(client)
    assert client.get("/api/sessions/nope/approvals").status_code == 404
    assert client.post("/api/sessions/nope/approvals/x", json={"approved": True}).status_code == 404
    assert client.post(f"/api/sessions/{sid}/approvals/{sid}:unknown", json={"approved": True}).status_code == 404


def test_api_an_engine_without_approvals_lists_none_and_decides_nothing(client: TestClient) -> None:
    _use(client, PlaceholderEngine())
    sid = _session(client)
    assert client.get(f"/api/sessions/{sid}/approvals").json() == []
    assert client.post(f"/api/sessions/{sid}/approvals/{sid}:x", json={"approved": True}).status_code == 404


def test_api_a_normal_chat_is_unchanged(client: TestClient) -> None:
    _use(client, _engine(FakeChatModel(reply="hello"), MemorySaver()))
    sid = _session(client)
    turn = client.post(f"/api/sessions/{sid}/messages", json={"content": "hi"}).json()
    assert (
        turn["pending"] is None and turn["assistant_message"]["content"] == "hello" and len(_messages(client, sid)) == 2
    )


def test_api_stream_reports_the_pause_and_saves_nothing_until_decided(client: TestClient) -> None:
    import json

    saver = MemorySaver()
    _use(client, _engine(saver=saver), saver)
    sid = _session(client)
    body = client.post(f"/api/sessions/{sid}/messages/stream", json={"content": ASK}).text
    events = [json.loads(b[6:]) for b in body.strip().split("\n\n") if b.startswith("data: ")]
    assert [e["type"] for e in events][-2:] == ["approval_required", "done"]
    assert events[-1]["pending"]["approval_id"] == events[-2]["pending"]["approval_id"]
    assert _messages(client, sid) == []  # paused: not saved, and the closed-tab safety net did not save it either
    approval_id = events[-1]["pending"]["approval_id"]
    assert client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": True}).status_code == 200
    assert len(_messages(client, sid)) == 2


class _FailsAfterTheTool(FakeChatModel):
    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        if messages and isinstance(messages[-1], ToolMessage):
            raise RuntimeError("the AI service is down")
        return super()._generate(messages, *args, **kwargs)


def test_api_if_the_final_answer_fails_nothing_is_saved_and_the_user_is_told_to_ask_again(client: TestClient) -> None:
    saver = MemorySaver()
    llm = _FailsAfterTheTool(reply="DONE", tool_name="calculator", tool_args={"expression": "6 * 7"})
    _use(client, _engine(llm, saver), saver)
    sid = _session(client)
    approval_id = client.post(f"/api/sessions/{sid}/messages", json={"content": ASK}).json()["pending"]["approval_id"]
    failed = client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": True})
    detail = failed.json()["detail"]  # T10: a code and a plain message, never the error text ("down")
    assert failed.status_code == 502 and detail["code"].startswith("E_")
    assert "ask the question again" in detail["message"] and "ref " in detail["message"]
    assert "down" not in detail["message"].replace("download", "")
    assert _messages(client, sid) == []  # nothing saved
    assert client.get(f"/api/sessions/{sid}/approvals").json() == []  # the decision is used up
    assert client.post(f"/api/sessions/{sid}/approvals/{approval_id}", json={"approved": True}).status_code == 404
    assert approval_id in _threads(saver)  # the snapshots stay, for inspection


def test_deleting_a_chat_removes_its_waiting_answers(client: TestClient) -> None:
    saver = MemorySaver()
    engine = _engine(saver=saver)
    _use(client, engine, saver)
    sid = _session(client)
    client.post(f"/api/sessions/{sid}/messages", json={"content": ASK})
    assert len(_threads(saver)) == 1
    client.app.state.components = Components(engine=engine, checkpointer=saver)  # type: ignore[attr-defined]
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    assert _threads(saver) == set()
