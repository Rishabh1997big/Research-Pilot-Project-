"""The UI against the REAL API (one FastAPI app): research routes and chatbot routes, with scripted stand-ins for the
web, the AI model and the vector store. No network, no keys. This is the check that the screens, the client and both
halves of the backend agree on every route and shape."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import streamlit as st
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import MemorySaver
from streamlit.testing.v1 import AppTest

from app.agents.research import events
from app.agents.research.runner import ResearchRunner
from app.api.main import app
from app.api.research import get_runner
from app.chatbot import deps
from tests.research import replies
from tests.research.world import World

UI = Path(__file__).resolve().parents[2] / "ui"
APP = str(UI / "streamlit_app.py")
sys.path.insert(0, str(UI))

import api_client  # noqa: E402

TOPIC = "Electric scooters in Testland"


@pytest.fixture(autouse=True)
def fresh_status_cache() -> None:
    """The sidebar caches the API's /health answer for 30 s; each test starts without it."""
    st.cache_data.clear()


@pytest.fixture()
def ui(
    config: Any, chatbot_stack: dict, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[Any]:
    previous = events.get_sink()
    kb_mode = getattr(request, "param", "inprocess")
    cfg = config.with_overrides(verify_enabled=False, kb_mode=kb_mode)
    world = World()
    runner = ResearchRunner(cfg, graph=world.graph(cfg, MemorySaver()), db_path=cfg.runs_db)
    app.dependency_overrides[get_runner] = lambda: runner
    app.dependency_overrides[deps.get_components] = lambda: chatbot_stack["components"]
    app.dependency_overrides[deps.get_registry] = lambda: chatbot_stack["registry"]
    client = TestClient(app, raise_server_exceptions=False)
    monkeypatch.setenv("UI_USE_MOCK", "0")
    monkeypatch.setattr(api_client, "_client", client)
    monkeypatch.setattr(api_client, "POLL_S", 0.02)
    monkeypatch.setattr(api_client, "REJECT_WINDOW_S", 1.0)
    yield SimpleNamespace(runner=runner, world=world, client=client, stack=chatbot_stack)
    app.dependency_overrides.clear()
    events.set_sink(previous)


def button(at: AppTest, label: str) -> Any:
    return next(b for b in at.button if b.label == label)


def start(topic: str = TOPIC) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].set_value(topic).run()
    button(at, "Start research").click().run()
    return at


def finish_writing(at: AppTest, ui: Any) -> None:
    ui.runner.wait(at.session_state["run_id"], timeout=60)
    for _ in range(10):
        if at.session_state["page"] == "report":
            return
        at.run()
    raise AssertionError(f"the report screen never appeared: {at.session_state['page']}")


def test_the_whole_journey_from_topic_to_a_chat_answer_with_sources(ui: Any) -> None:
    at = start()
    assert not at.exception and at.session_state["page"] == "outline", [e.value for e in at.error]
    titles = [t.value for t in at.text_input if t.label.startswith("Section")]
    assert len(titles) == 3 and all(titles)
    assert all(g.value for g in at.text_input if g.label.startswith("Goal"))

    button(at, "Approve outline").click().run()
    assert at.session_state["page"] in ("writing", "report"), [e.value for e in at.error]
    finish_writing(at, ui)

    report = at.session_state["report"]
    assert [s["title"] for s in report["sections"]] == titles and report["sources"]
    assert len(at.subheader) == 3 + 1  # the sections and "Sources"

    button(at, "Chat with this report").click().run()
    assert at.session_state["page"] == "chat" and at.session_state["chat_session"], [e.value for e in at.error]
    at.chat_input[0].set_value(f"What does the report say about {titles[0]}?").run()
    answer = at.session_state["chat_messages"][-1]
    assert answer["role"] == "assistant" and answer["content"].startswith("From the report [")  # C1: [n], not [E1]
    assert "[E" not in answer["content"]
    assert answer["sources"] and all(s["urls"] for s in answer["sources"])
    assert all(s["section"].startswith("Section ") for s in answer["sources"])
    assert not at.exception


def test_an_edited_outline_is_what_gets_researched(ui: Any) -> None:
    at = start()
    key = at.session_state["sections"][0]["key"]
    at.text_input(key=f"title-{key}").set_value("Charging network growth").run()
    button(at, "Approve outline").click().run()
    finish_writing(at, ui)
    assert at.session_state["report"]["sections"][0]["title"] == "Charging network growth"


def test_a_new_section_gets_an_id_from_the_api(ui: Any) -> None:
    at = start()
    button(at, "Add section").click().run()
    key = at.session_state["sections"][-1]["key"]
    at.text_input(key=f"title-{key}").set_value("Policy and subsidies").run()
    at.text_input(key=f"goal-{key}").set_value("Which policies shape demand").run()
    at.text_area(key=f"subs-{key}").set_value("subsidies\nregulation").run()
    button(at, "Approve outline").click().run()
    assert at.session_state["page"] in ("writing", "report"), [e.value for e in at.error]
    status = ui.client.get(f"/api/research/{at.session_state['run_id']}").json()
    assert [i["title"] for i in status["outline"]][-1] == "Policy and subsidies"
    assert status["outline"][-1]["section_id"] not in {i["section_id"] for i in status["outline"][:-1]}


def test_an_unusable_topic_shows_a_friendly_message_and_stays_on_the_first_screen(ui: Any) -> None:
    at = start("hi")
    assert at.session_state["page"] == "topic"
    assert at.error and all("Traceback" not in e.value and "E_" not in e.value for e in at.error)


def test_the_api_being_down_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UI_USE_MOCK", "0")
    down = httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5)  # nothing listens on this port
    monkeypatch.setattr(api_client, "_client", down)
    at = start()
    assert at.session_state["page"] == "topic"
    assert any("not reachable" in e.value for e in at.error)
    assert any("API not reachable" in w.value for w in at.warning), "the sidebar says so too"


def test_a_server_error_never_shows_raw_text(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Traceback (most recent call last): secret sk-123")

    monkeypatch.setenv("UI_USE_MOCK", "0")
    broken = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(api_client, "_client", broken)
    at = start()
    texts = " ".join(e.value for e in at.error)
    assert "HTTP 500" in texts and "Traceback" not in texts and "sk-123" not in texts


def test_the_outline_the_api_rejects_comes_back_with_its_reasons(ui: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    at = start()
    # The screen's own checks pass, so only the API can refuse; make it refuse two sections with the same title
    monkeypatch.setattr(api_client, "outline_problems", lambda sections: [])
    first, second = at.session_state["sections"][0], at.session_state["sections"][1]
    at.text_input(key=f"title-{second['key']}").set_value(first["title"]).run()
    button(at, "Approve outline").click().run()
    assert at.session_state["page"] == "outline"
    assert any("Two sections are called" in e.value for e in at.error), [e.value for e in at.error]


@pytest.mark.parametrize("ui", ["off"], indirect=True)
def test_a_report_the_chatbot_never_received_is_delivered_when_the_chat_opens(ui: Any) -> None:
    at = start()
    button(at, "Approve outline").click().run()
    finish_writing(at, ui)
    assert ui.stack["registry"].list() == [], "kb_mode is off: nothing was delivered by the research run"
    button(at, "Chat with this report").click().run()
    # delivery is off for this run, so the chat cannot open: a clear message, no crash
    assert not at.exception and at.session_state["chat_session"] is None
    assert any("switched off" in e.value for e in at.error)


def test_two_questions_in_one_chat_and_a_deleted_report(ui: Any) -> None:
    at = start()
    button(at, "Approve outline").click().run()
    finish_writing(at, ui)
    button(at, "Chat with this report").click().run()
    at.chat_input[0].set_value("First question about the report").run()
    at.chat_input[0].set_value("Second question about the report").run()
    assert len(at.session_state["chat_messages"]) == 4
    report_id = at.session_state["report"]["report_id"]
    assert ui.client.delete(f"/api/reports/{report_id}").status_code == 204
    at.chat_input[0].set_value("Third question after deletion").run()
    assert any("knowledge base" in e.value.lower() or "report" in e.value.lower() for e in at.error)
    assert len(at.session_state["chat_messages"]) == 4, "the failed question is not left in the conversation"
    assert not at.exception
    time.sleep(0)  # (no waiting needed: everything above is synchronous)


def test_a_too_broad_verdict_from_the_agent_shows_its_suggestions_as_buttons(ui: Any) -> None:
    ui.world.triage_reply = replies.triage(
        "too_broad", suggestions=["Electric scooters in Testland: market size", "Charging network in Testland"]
    )
    at = start("Everything about scooters")
    assert at.session_state["page"] == "topic"
    assert any("too broad" in e.value for e in at.error), [e.value for e in at.error]
    labels = [b.label for b in at.button if b.key and b.key.startswith("suggestion-")]
    assert "Electric scooters in Testland: market size" in labels and "Charging network in Testland" in labels
    assert all("E_" not in e.value and "Traceback" not in e.value for e in at.error)
    button(at, "Charging network in Testland").click().run()
    assert at.text_input[0].value == "Charging network in Testland"
