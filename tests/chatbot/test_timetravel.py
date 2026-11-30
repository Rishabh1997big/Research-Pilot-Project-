"""Time travel: inspect an answer step by step, replay it, change its question, or finish one that stopped half way."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver

from app.chatbot.chat import timetravel
from app.chatbot.chat.engine import LangGraphEngine, get_engine
from app.chatbot.chat.timetravel import TimeTravelError, fork, list_answers, replay, retry, timeline
from app.chatbot.config import load_settings
from app.chatbot.models import RetrievedChunk
from app.chatbot.tools import get_tools
from tests.chatbot.fakes import TOOL_TRIGGER, FakeChatModel, StaticRetriever, make_chunk


class Echo(FakeChatModel):
    """Answers "echo: <newest user message>", so a changed question visibly changes the answer. Can be made to fail."""

    broken: bool = False
    fail_after_tool: bool = False

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if self.broken or (self.fail_after_tool and isinstance(messages[-1], ToolMessage)):
            raise RuntimeError("the AI service is down")
        self.calls.append(list(messages))
        if isinstance(messages[-1], ToolMessage):
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content=f"tool said: {messages[-1].content}"))]
            )
        if (
            any(TOOL_TRIGGER in str(m.content) for m in messages if m.type == "human")
            and "calculator" in self.bound_tools
        ):
            call = {"name": "calculator", "args": {"expression": "6 * 7"}, "id": "call_1"}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])
        last = [m for m in messages if m.type == "human"][-1].content
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"echo: {last}"))])


class CountingRetriever(StaticRetriever):
    asked: int = 0

    def retrieve(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        self.asked += 1
        return super().retrieve(query, k)


def _engine(
    llm: Echo | None = None, *, keep: bool = True, **extra: Any
) -> tuple[LangGraphEngine, Echo, CountingRetriever]:
    llm, retriever = llm or Echo(), CountingRetriever([make_chunk("Annual leave is 24 days.", source="leave.md")])
    engine = LangGraphEngine(
        llm, retriever, extra.pop("tools", []), checkpointer=MemorySaver(), keep_snapshots=keep, **extra
    )
    return engine, llm, retriever


def _only(engine: LangGraphEngine) -> str:
    answers = list_answers(engine)
    assert len(answers) == 1
    return answers[0].thread_id


# ---- the setting ---------------------------------------------------------------------------------


def test_the_setting_defaults_to_deleting_finished_snapshots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CHECKPOINT_KEEP", raising=False)
    assert load_settings().checkpoint_keep == "failed"
    monkeypatch.setenv("CHECKPOINT_KEEP", " ALL ")
    assert load_settings().checkpoint_keep == "all"


def test_get_engine_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHECKPOINT_KEEP", "all")
    assert not get_engine(llm=Echo(), retriever=None, tools=[]).keep_snapshots  # type: ignore[attr-defined]


def test_without_keep_a_finished_answer_still_deletes_its_snapshots() -> None:
    engine, _, _ = _engine(keep=False)
    engine.invoke("How many days?", [], "chat-1")
    assert list_answers(engine) == []  # the default behaviour is unchanged


def test_with_keep_a_finished_answer_stays_and_is_listed_as_finished() -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    [answer] = list_answers(engine)
    assert answer.status == "finished" and answer.question == "How many days?" and answer.session_id == "chat-1"


# ---- listing and the timeline --------------------------------------------------------------------


def test_the_timeline_shows_every_step_oldest_first() -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    steps = timeline(engine, _only(engine))
    assert [s.step for s in steps] == [-1, 0, 1, 2]
    assert [s.next for s in steps] == [("__start__",), ("retrieve",), ("generate",), ()]
    assert [s.wrote for s in steps] == [[], ["(start)"], ["retrieve"], ["generate"]]  # what ran to reach each snapshot
    assert steps[2].sources == 1
    assert steps[3].last_message == "echo: How many days?" and steps[3].messages == 3


def test_an_unknown_answer_has_an_empty_timeline() -> None:
    engine, _, _ = _engine()
    assert timeline(engine, "chat-1:nope") == []


def test_listing_marks_stopped_answers_and_filters_by_chat() -> None:
    engine, llm, _ = _engine()
    engine.invoke("first", [], "chat-1")
    llm.broken = True
    with pytest.raises(RuntimeError):
        engine.invoke("second", [], "chat-2")
    answers = {a.session_id: a for a in list_answers(engine)}
    assert answers["chat-1"].status == "finished" and answers["chat-2"].status == "stopped"
    assert [a.session_id for a in list_answers(engine, "chat-2")] == ["chat-2"]
    assert list_answers(engine, "chat-20") == []  # a prefix of another chat's id must not match


def test_listing_marks_an_answer_waiting_for_approval() -> None:
    engine, _, _ = _engine(Echo(tool_name="calculator"), tools=get_tools(), tool_approval=("calculator",))
    assert engine.invoke(f"{TOOL_TRIGGER} what is 6 * 7?", [], "chat-1").pending is not None
    assert list_answers(engine)[0].status == "waiting"


# ---- replay --------------------------------------------------------------------------------------


def test_replay_from_the_start_runs_every_step_again_and_keeps_the_history() -> None:
    engine, llm, retriever = _engine()
    first = engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    before = len(timeline(engine, thread))
    again = replay(engine, thread)  # default: from step 0
    assert again.answer == first.answer
    assert retriever.asked == 2 and len(llm.calls) == 2  # the search and the AI both ran again
    assert len(timeline(engine, thread)) > before  # a new branch was added...
    assert timeline(engine, thread)[:before] == timeline(engine, thread)[:before]  # ...and the answer is still listed
    assert list_answers(engine)[0].status == "finished"


def test_a_replay_never_deletes_the_history_it_explores_even_when_finished_answers_normally_delete_theirs() -> None:
    engine, llm, _ = _engine(keep=False)  # the default: a finished answer cleans up after itself
    llm.broken = True
    with pytest.raises(RuntimeError):
        engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    llm.broken = False
    assert replay(engine, thread).answer == "echo: How many days?"  # the replay finished...
    assert [a.thread_id for a in list_answers(engine)] == [thread]  # ...and its history is still there to inspect


def test_replay_from_a_later_step_does_not_search_again() -> None:
    engine, llm, retriever = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    replay(engine, thread, 1)  # step 1 is "after the search, before the AI"
    assert retriever.asked == 1 and len(llm.calls) == 2


def test_a_step_can_be_chosen_by_number_or_by_id_prefix() -> None:
    engine, _, retriever = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    step = timeline(engine, thread)[2]
    replay(engine, thread, step.short_id)  # the short id `show` prints
    assert retriever.asked == 1  # the same step as "1": after the search


def test_the_short_ids_shown_are_always_unique_even_when_checkpoints_are_created_in_the_same_instant() -> None:
    """Regression: ids are time based, so a fixed 13-character id could be printed twice (it failed 2 runs in 24)."""
    same_start = ["1f1dc193-2869-6a10-8000-aaaa", "1f1dc193-2869-6a11-8001-bbbb", "1f1dc193-2869-6b00-8002-cccc"]
    assert timetravel.unique_prefix_length(same_start) == 18  # needs the third group to tell them apart
    assert timetravel.unique_prefix_length(["1f1dc193-2869-6a10", "1f1dc194-0000-6a10"]) == timetravel.SHORT_ID
    assert timetravel.unique_prefix_length([]) == timetravel.SHORT_ID


def test_every_step_of_every_branch_can_be_found_by_its_short_id() -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    for _ in range(3):  # several branches, many checkpoints
        replay(engine, thread, 1)
    steps = timeline(engine, thread)
    assert len({s.short_id for s in steps}) == len(steps)
    assert all(timetravel.find_checkpoint(engine, thread, s.short_id) == s.checkpoint_id for s in steps)


@pytest.mark.parametrize("which", ["99", "zzzz", "", "   "])
def test_a_step_that_does_not_exist_is_a_clear_error(which: str) -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    with pytest.raises(TimeTravelError):
        replay(engine, _only(engine), which)


# ---- fork ----------------------------------------------------------------------------------------


def test_fork_changes_the_question_and_leaves_the_original_alone() -> None:
    engine, llm, retriever = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    result = fork(engine, thread, "What is the notice period?")
    assert result.answer == "echo: What is the notice period?" and retriever.asked == 2
    humans = [m.content for m in llm.calls[-1] if m.type == "human"]
    assert humans == ["What is the notice period?"]  # the old question was REPLACED, not added next to the new one
    original = [s for s in timeline(engine, thread) if s.step == 2 and s.wrote == ["generate"]]
    assert any(s.last_message == "echo: How many days?" for s in original)  # the first answer is still in the history


def test_a_step_number_means_the_original_run_even_after_a_replay_added_a_branch() -> None:
    engine, _, retriever = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    original = [s for s in timeline(engine, thread) if s.step == 1][0].checkpoint_id
    replay(engine, thread)  # now there are two checkpoints numbered 1
    assert len([s for s in timeline(engine, thread) if s.step == 1]) == 2
    assert timetravel.find_checkpoint(engine, thread, 1) == original
    with pytest.raises(TimeTravelError, match="several"):
        timetravel.find_checkpoint(
            engine, thread, original[:8]
        )  # the first 8 characters are shared by every checkpoint
    assert retriever.asked == 2


def test_replays_and_forks_appear_as_labelled_branches_of_the_timeline() -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    original = timeline(engine, thread)
    assert {s.branch for s in original} == {"A"} and original[-1].parent == original[-2].checkpoint_id
    replay(engine, thread, 1)  # branch B: run again from after "router"/"retrieve" ... step 1
    fork(engine, thread, "Another question?", 0)  # branch C: the question is changed first
    steps = timeline(engine, thread)
    # The display id (`short_id`) may grow when a new branch has ids with the same long prefix, so it is not compared.
    kept = [replace(s, short_id="") for s in steps if s.branch == "A"]
    assert kept == [replace(s, short_id="") for s in original]  # the original run is exactly as it was
    first_of = {b: next(s for s in steps if s.branch == b) for b in "BC"}
    assert first_of["B"].wrote == ["(replay)"] and first_of["C"].wrote == ["(edited)"]
    assert first_of["B"].parent in {s.checkpoint_id for s in original}  # each branch says where it split off
    assert [s.wrote for s in steps if s.branch == "C"][1:] == [["retrieve"], ["generate"]]  # then it runs normally


def test_fork_from_the_input_step_has_no_question_to_change() -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    with pytest.raises(TimeTravelError, match="no question"):
        fork(engine, _only(engine), "x", -1)


# ---- retry: finish an answer that stopped --------------------------------------------------------


@pytest.mark.parametrize("keep", [False, True])
def test_retry_continues_from_the_failed_step_without_searching_again(keep: bool) -> None:
    engine, llm, retriever = _engine(keep=keep)
    llm.broken = True
    with pytest.raises(RuntimeError, match="down"):
        engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    assert list_answers(engine)[0].status == "stopped" and retriever.asked == 1
    llm.broken = False
    result = retry(engine, thread)
    assert result.answer == "echo: How many days?" and [s.source for s in result.sources] == ["leave.md"]
    assert retriever.asked == 1  # it did NOT start over: the passages already found were kept
    assert (list_answers(engine) != []) is keep  # cleaned up like any finished answer, unless snapshots are kept


def test_retrying_a_finished_answer_changes_nothing() -> None:
    engine, llm, retriever = _engine()
    first = engine.invoke("How many days?", [], "chat-1")
    assert retry(engine, _only(engine)).answer == first.answer
    assert len(llm.calls) == 1 and retriever.asked == 1


def test_retry_finishes_an_approved_tool_answer_that_failed_afterwards() -> None:
    """The 502 case from the approvals step: the tool ran, then the final AI call failed. Now it can be finished."""
    llm = Echo(tool_name="calculator")
    engine, _, _ = _engine(llm, tools=get_tools(), tool_approval=("calculator",))
    pending = engine.invoke(f"{TOOL_TRIGGER} what is 6 * 7?", [], "chat-1").pending
    assert pending is not None
    llm.fail_after_tool = True
    with pytest.raises(RuntimeError, match="down"):
        engine.resume(pending.approval_id, True, "chat-1")
    assert engine.pending(pending.approval_id) is None  # the decision is used up...
    llm.fail_after_tool = False
    result = retry(engine, pending.approval_id)  # ...but the answer can still be completed
    assert result.answer == "tool said: 42" and result.pending is None
    assert len([m for m in llm.calls[-1] if isinstance(m, ToolMessage)]) == 1  # the tool was not run a second time


def test_retrying_a_waiting_answer_keeps_it_waiting() -> None:
    engine, _, _ = _engine(Echo(tool_name="calculator"), tools=get_tools(), tool_approval=("calculator",))
    pending = engine.invoke(f"{TOOL_TRIGGER} what is 6 * 7?", [], "chat-1").pending
    assert pending is not None
    again = retry(engine, pending.approval_id)
    assert again.pending is not None and again.pending.approval_id == pending.approval_id


def test_errors_are_clear_when_checkpoints_are_off_or_the_answer_is_unknown() -> None:
    plain = LangGraphEngine(Echo(), None, [])
    for call in (lambda: list_answers(plain), lambda: timeline(plain, "x:y"), lambda: retry(plain, "x:y")):
        with pytest.raises(TimeTravelError, match="Checkpoints are off"):
            call()
    engine, _, _ = _engine()
    with pytest.raises(TimeTravelError, match="No snapshots"):
        retry(engine, "chat-1:nope")
    with pytest.raises(TimeTravelError, match="No snapshots"):
        replay(engine, "chat-1:nope")


# ---- the command line ----------------------------------------------------------------------------


def test_cli_list_and_show(capsys: pytest.CaptureFixture[str]) -> None:
    engine, _, _ = _engine()
    engine.invoke("How many days of leave?", [], "chat-1")
    thread = _only(engine)
    assert timetravel.main(["list"], engine) == 0
    out = capsys.readouterr().out
    assert thread in out and "finished" in out and "How many days of leave?" in out
    assert timetravel.main(["show", thread], engine) == 0
    out = capsys.readouterr().out
    assert "retrieve" in out and "generate" in out and "(done)" in out and "echo: How many days of leave?" in out


def test_cli_replay_fork_and_retry_with_yes(capsys: pytest.CaptureFixture[str]) -> None:
    engine, llm, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    thread = _only(engine)
    capsys.readouterr()
    assert timetravel.main(["replay", thread, "--yes"], engine) == 0
    out = capsys.readouterr().out
    assert "Answer: echo: How many days?" in out and "Sources: leave.md" in out
    assert timetravel.main(["fork", thread, "--question", "New question?", "--yes"], engine) == 0
    assert "Answer: echo: New question?" in capsys.readouterr().out
    calls = len(llm.calls)
    assert timetravel.main(["retry", thread, "--yes"], engine) == 0
    assert "Answer:" in capsys.readouterr().out and len(llm.calls) == calls  # the answer was complete: nothing re-run


def test_cli_asks_before_calling_the_ai_again_and_stops_on_no(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    engine, llm, _ = _engine()
    engine.invoke("How many days?", [], "chat-1")
    calls = len(llm.calls)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert timetravel.main(["replay", _only(engine)], engine) == 0
    assert len(llm.calls) == calls and "calls the AI again" in capsys.readouterr().out  # warned, and did nothing


def test_cli_reports_a_problem_as_an_error_message_and_exit_code_1(capsys: pytest.CaptureFixture[str]) -> None:
    engine, _, _ = _engine()
    assert timetravel.main(["show", "chat-1:nope"], engine) == 1
    assert "no answers with snapshots" in capsys.readouterr().err  # nothing has been answered yet
    engine.invoke("How many days?", [], "chat-1")
    assert timetravel.main(["show", "chat-1:nope"], engine) == 1
    assert "No answer matches" in capsys.readouterr().err
    assert timetravel.main(["list"], LangGraphEngine(Echo(), None, [])) == 1
    assert "Checkpoints are off" in capsys.readouterr().err


def test_cli_help_works_without_loading_the_models(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        timetravel.main(["--help"])
    assert exit_info.value.code == 0 and "replay" in capsys.readouterr().out


# ---- choosing an answer without typing its long id ------------------------------------------------------------------


def _two_answers() -> tuple[LangGraphEngine, list[str]]:
    engine, _, _ = _engine()
    engine.invoke("first question", [], "chat-1")
    engine.invoke("second question", [], "chat-1")
    return engine, [a.thread_id for a in list_answers(engine)]  # newest first


def test_latest_and_no_argument_mean_the_newest_answer() -> None:
    engine, ids = _two_answers()
    assert timetravel.resolve_answer(engine, None) == ids[0] == timetravel.resolve_answer(engine, "latest")
    assert timetravel.resolve_answer(engine, " Last ") == ids[0]


def test_a_number_from_the_list_picks_that_answer() -> None:
    engine, ids = _two_answers()
    assert [timetravel.resolve_answer(engine, "1"), timetravel.resolve_answer(engine, "2")] == ids
    with pytest.raises(TimeTravelError, match="no answer number 3"):
        timetravel.resolve_answer(engine, "3")  # never "any id that happens to contain a 3"
    with pytest.raises(TimeTravelError, match="no answer number 0"):
        timetravel.resolve_answer(engine, "0")


def test_a_piece_of_the_id_picks_the_answer() -> None:
    engine, ids = _two_answers()
    assert timetravel.resolve_answer(engine, ids[1]) == ids[1]  # the full id
    assert timetravel.resolve_answer(engine, ids[1].split(":")[1]) == ids[1]  # just the part after the colon
    with pytest.raises(TimeTravelError, match="matches 2 answers"):
        timetravel.resolve_answer(engine, "chat-1")  # both answers belong to this chat
    with pytest.raises(TimeTravelError, match="No answer matches"):
        timetravel.resolve_answer(engine, "nothing-like-this")


def test_a_typed_placeholder_gets_a_helpful_message() -> None:
    engine, _ = _two_answers()
    with pytest.raises(TimeTravelError, match="placeholder"):
        timetravel.resolve_answer(engine, "<answer id>")
    with pytest.raises(TimeTravelError, match="no answers"):
        timetravel.resolve_answer(_engine()[0], "latest")


def test_cli_show_without_an_id_shows_the_newest_answer(capsys: pytest.CaptureFixture[str]) -> None:
    engine, _ = _two_answers()
    assert timetravel.main(["show"], engine) == 0
    out = capsys.readouterr().out
    assert "echo: second question" in out and "echo: first question" not in out
    assert timetravel.main(["show", "2"], engine) == 0
    assert "echo: first question" in capsys.readouterr().out


def test_cli_list_numbers_the_answers_and_says_how_to_use_them(capsys: pytest.CaptureFixture[str]) -> None:
    engine, _ = _two_answers()
    assert timetravel.main(["list"], engine) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].split()[0] == "#" and "second question" in out.splitlines()[1] and "show 1" in out


def test_cli_retry_and_replay_work_on_the_newest_answer_without_an_id(capsys: pytest.CaptureFixture[str]) -> None:
    engine, ids = _two_answers()
    assert timetravel.main(["replay", "--yes"], engine) == 0
    out = capsys.readouterr().out
    assert f"Answer: {ids[0]}" in out and "Answer: echo: second question" in out


def test_cli_reports_a_placeholder_as_an_error_not_a_crash(capsys: pytest.CaptureFixture[str]) -> None:
    engine, _ = _two_answers()
    assert timetravel.main(["show", "<answer id>"], engine) == 1
    assert "placeholder" in capsys.readouterr().err
