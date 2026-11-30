"""The whole UI flow in mock mode: topic -> outline -> writing -> report -> chat (no network, no keys)."""

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

UI = Path(__file__).resolve().parent.parent / "ui"
APP = str(UI / "streamlit_app.py")
sys.path.insert(0, str(UI))

import api_client  # noqa: E402


@pytest.fixture(autouse=True)
def mock_api(monkeypatch):
    monkeypatch.setenv("UI_USE_MOCK", "1")
    monkeypatch.setattr(api_client, "MOCK_DELAY", 0)
    api_client._MOCK_POLLS.clear()


def button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def at_outline() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].set_value("Electric two-wheelers").run()
    button(at, "Start research").click().run()
    return at


def at_report() -> AppTest:
    at = at_outline()
    button(at, "Approve outline").click().run()
    assert at.session_state["page"] == "writing"
    for _ in range(10):  # each run asks for progress once, like the timer does in the browser
        if at.session_state["page"] == "report":
            break
        at.run()
    return at


def test_the_outline_shows_a_goal_for_each_section():
    at = at_outline()
    goals = [t for t in at.text_input if t.label.startswith("Goal")]
    assert len(goals) == 4 and all(g.value for g in goals)


def test_a_section_without_a_goal_blocks_approval_and_says_why():
    at = at_outline()
    key = at.session_state["sections"][0]["key"]
    at.text_input(key=f"goal-{key}").set_value("").run()
    assert button(at, "Approve outline").disabled
    assert any("needs a goal" in w.value for w in at.warning)


def test_too_few_sections_blocks_approval():
    at = at_outline()
    for _ in range(2):
        button(at, "Remove").click().run()
    assert button(at, "Approve outline").disabled
    assert any("at least 3 sections" in w.value for w in at.warning)


def test_a_section_with_no_subtopics_blocks_approval():
    at = at_outline()
    key = at.session_state["sections"][1]["key"]
    at.text_area(key=f"subs-{key}").set_value("").run()
    assert button(at, "Approve outline").disabled
    assert any("subtopics" in w.value for w in at.warning)


def test_progress_then_the_report_screen():
    at = at_report()
    assert not at.exception
    assert at.session_state["page"] == "report"
    assert len(at.subheader) == 5  # 4 sections + Sources
    assert any("Market overview" in s.value for s in at.subheader)
    assert any("https://example.com/market" in m.value for m in at.markdown)


def test_chat_answers_with_sources_and_keeps_the_conversation():
    at = at_report()
    button(at, "Chat with this report").click().run()
    assert at.session_state["page"] == "chat" and at.session_state["chat_session"] == "mock-session-1"
    at.chat_input[0].set_value("What is the market size?").run()
    messages = at.session_state["chat_messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["sources"][0]["urls"] == ["https://example.com/market"]
    at.chat_input[0].set_value("And the players?").run()
    assert len(at.session_state["chat_messages"]) == 4
    assert not at.exception


def test_back_to_the_report_keeps_the_chat():
    at = at_report()
    button(at, "Chat with this report").click().run()
    at.chat_input[0].set_value("Hello?").run()
    button(at, "Back to the report").click().run()
    assert at.session_state["page"] == "report"
    button(at, "Chat with this report").click().run()
    assert len(at.session_state["chat_messages"]) == 2


def test_a_new_topic_clears_the_report_and_the_chat():
    at = at_report()
    button(at, "Chat with this report").click().run()
    at.chat_input[0].set_value("Hello?").run()
    button(at, "Start a new topic").click().run()
    assert at.session_state["page"] == "topic"
    for name in ("report", "chat_session"):
        assert at.session_state[name] is None
    assert at.session_state["chat_messages"] == []


def test_blank_chat_input_sends_nothing():
    at = at_report()
    button(at, "Chat with this report").click().run()
    at.chat_input[0].set_value("   ").run()
    assert at.session_state["chat_messages"] == []


# ---------- the client's own rules ----------


def test_outline_problems_in_plain_words():
    good = [{"title": f"T{i}", "goal": "g", "subtopics": ["a"]} for i in range(3)]
    assert api_client.outline_problems(good) == []
    bad = [{"title": "Same", "goal": "", "subtopics": []}, {"title": "same", "goal": "g", "subtopics": ["a"] * 7}]
    text = " ".join(api_client.outline_problems(bad))
    assert "at least 3" in text and "Two sections are called" in text and "needs a goal" in text and "subtopics" in text
    long_title = [{"title": "x" * 71, "goal": "g", "subtopics": ["a"]}] * 3
    assert "longer than" in " ".join(api_client.outline_problems(long_title))


def test_section_shapes_convert_both_ways():
    api = {"section_id": "s2", "title": "T", "goal": "G", "subtopics": ["a"]}
    ui = api_client.to_ui_section(api)
    assert ui == {"id": "s2", "title": "T", "goal": "G", "subtopics": ["a"]}
    assert api_client.to_api_section(ui) == api
    assert "section_id" not in api_client.to_api_section({**ui, "id": None})  # a new section gets its id from the API


# ---------- a topic that is too broad: the suggestions are offered as buttons ----------


def test_a_too_broad_topic_offers_narrower_topics_as_buttons():
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].set_value("AI").run()
    button(at, "Start research").click().run()
    assert at.session_state["page"] == "topic"
    assert any("too broad" in e.value for e in at.error)
    labels = [b.label for b in at.button if b.key and b.key.startswith("suggestion-")]
    assert labels == [
        "AI in healthcare diagnostics",
        "AI regulation in the European Union",
        "AI coding assistants adoption",
    ]


def test_clicking_a_suggestion_fills_the_topic_and_it_can_be_started():
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].set_value("AI").run()
    button(at, "Start research").click().run()
    button(at, "AI in healthcare diagnostics").click().run()
    assert at.text_input[0].value == "AI in healthcare diagnostics"
    assert not at.error, "the old message is gone once a suggestion is picked"
    button(at, "Start research").click().run()
    assert at.session_state["page"] == "outline"


def test_a_new_attempt_clears_the_old_message():
    at = AppTest.from_file(APP, default_timeout=90).run()
    at.text_input[0].set_value("AI").run()
    button(at, "Start research").click().run()
    at.text_input[0].set_value("Quick commerce in India").run()
    button(at, "Start research").click().run()
    assert at.session_state["page"] == "outline" and not at.error


def test_an_interrupted_run_shows_a_message_and_a_resume_button(monkeypatch):
    resumed = []
    interrupted = {"status": "interrupted", "done": 2, "total": 4, "warnings": [], "problem": None, "interrupted": True}
    at = at_outline()
    button(at, "Approve outline").click().run()
    monkeypatch.setattr(api_client, "get_progress", lambda run_id: dict(interrupted))
    monkeypatch.setattr(api_client, "resume_research", resumed.append)
    at.run()
    assert any(api_client.INTERRUPTED_MESSAGE in w.value for w in at.warning)
    button(at, "Resume").click().run()
    assert resumed == [at.session_state["run_id"]] and not at.exception


def test_sections_appear_on_the_writing_screen_as_they_are_written():
    at = at_outline()
    button(at, "Approve outline").click().run()
    seen = False
    for _ in range(4):
        at.run()
        seen = seen or any("Draft text of Market overview" in m.value for m in at.markdown)
        if at.session_state["page"] == "report":
            break
    assert seen and not at.exception
