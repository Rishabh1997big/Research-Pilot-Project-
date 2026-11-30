"""Time travel: look at how an answer was produced, step by step, and replay, change or finish it.

Needs checkpoints (CHECKPOINTING=sqlite; add CHECKPOINT_KEEP=all to keep finished answers). Commands:

    uv run python -m app.chat.timetravel list              the answers, numbered (1 = newest)
    uv run python -m app.chat.timetravel show [N|latest]   the timeline of one answer
    uv run python -m app.chat.timetravel retry             finish the newest answer if it stopped
    uv run python -m app.chat.timetravel replay [N] --from STEP   run again from an earlier step
    uv run python -m app.chat.timetravel fork N --question "..."   change the question first, then run again

Replay and fork run the steps again (new AI calls, tools run again) and add a new branch; the original steps are never
changed. Retry continues from the last step that completed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import HumanMessage

from app.chatbot.models import EngineResult

SHORT_ID = 13


class TimeTravelError(RuntimeError):
    """Something the caller can fix: checkpoints are off, or the answer or step does not exist."""


@dataclass
class Step:
    """One saved snapshot in an answer's timeline."""

    step: int
    checkpoint_id: str
    next: tuple[str, ...]
    created_at: str
    wrote: list[str]
    messages: int
    last_message: str
    route: str
    sources: int
    branch: str = "A"
    parent: str = ""
    short_id: str = ""


@dataclass
class Answer:
    """One answer that has snapshots."""

    thread_id: str
    session_id: str
    question: str
    status: str
    updated: str


def _thread(thread_id: str, checkpoint_id: str | None = None) -> dict[str, Any]:
    configurable = {"thread_id": thread_id, "checkpoint_ns": ""}
    if checkpoint_id is not None:
        configurable["checkpoint_id"] = checkpoint_id
    return {"configurable": configurable, "metadata": {"session_id": thread_id.split(":")[0]}}


def _need_saver(engine: Any) -> Any:
    saver = getattr(engine, "checkpointer", None)
    if saver is None:
        raise TimeTravelError("Checkpoints are off. Set CHECKPOINTING=sqlite (and CHECKPOINT_KEEP=all) in .env first.")
    return saver


def _last_human(values: dict[str, Any]) -> Any:
    return next((m for m in reversed(values.get("messages", [])) if isinstance(m, HumanMessage)), None)


def list_answers(engine: Any, session_id: str | None = None) -> list[Answer]:
    """Answers that have snapshots, newest first. `session_id` limits them to one chat."""
    saver = _need_saver(engine)
    newest: dict[str, str] = {}
    for item in saver.list(None):
        thread_id = str(item.config["configurable"]["thread_id"])
        newest[thread_id] = max(newest.get(thread_id, ""), str(item.checkpoint.get("ts", "")))
    answers = []
    for thread_id, stamp in newest.items():
        if session_id is not None and not thread_id.startswith(f"{session_id}:"):
            continue
        snapshot = engine.graph.get_state(_thread(thread_id))
        waiting = any(task.interrupts for task in snapshot.tasks)
        human = _last_human(snapshot.values)
        answers.append(
            Answer(
                thread_id=thread_id,
                session_id=thread_id.split(":")[0],
                question=human.text if human is not None else "",
                status="waiting" if waiting else ("stopped" if snapshot.next else "finished"),
                updated=stamp,
            )
        )
    return sorted(answers, key=lambda a: a.updated, reverse=True)


def unique_prefix_length(ids: list[str], minimum: int = SHORT_ID) -> int:
    """How many characters of each id are needed to tell them apart (at least `minimum`).

    The ids are time-based, so two checkpoints made in the same fraction of a millisecond share a long start; a fixed
    length would sometimes print two identical short ids.
    """
    length = minimum
    while len({i[:length] for i in ids}) < len(set(ids)):
        length += 1
    return length


def _produced_by(source: str, parent: Step | None) -> list[str]:
    """What produced a snapshot. LangGraph records no step name, but it records HOW a snapshot came to be, and the
    parent snapshot knows which step was due to run next."""
    if source == "input":
        return []
    if source == "fork":
        return ["(replay)"]
    if source == "update":
        return ["(edited)"]
    return ["(start)" if name == "__start__" else name for name in (parent.next if parent else ())]


def resolve_answer(engine: Any, ref: str | None) -> str:
    """The id of the answer that `ref` names, so nobody has to type a long id.

    `ref` can be: nothing or "latest" (the newest answer), the number from the `#` column of `list` (1 is the newest),
    the full answer id, or any piece of the id that identifies one answer (for example the part after the colon).
    A short number is always a position in the list; ids are matched as text only when they are longer or not numeric.
    """
    answers = list_answers(engine)
    if not answers:
        raise TimeTravelError(
            "There are no answers with snapshots yet. (Is CHECKPOINTING on, and CHECKPOINT_KEEP=all?)"
        )
    text = (ref or "latest").strip()
    if text.startswith("<") or text.endswith(">"):
        raise TimeTravelError(
            f"{text!r} is only a placeholder. Use a real id, the number from `list`, or the word latest (no < > signs)."
        )
    if text.lower() in ("latest", "last", "newest"):
        return answers[0].thread_id
    if text.isdigit() and len(text) <= 3:
        if 1 <= int(text) <= len(answers):
            return answers[int(text) - 1].thread_id
        raise TimeTravelError(f"There is no answer number {text}: the list has {len(answers)}. Run `list` to see them.")
    exact = [a for a in answers if a.thread_id == text]
    matches = exact or [a for a in answers if text in a.thread_id]
    if len(matches) == 1:
        return matches[0].thread_id
    if matches:
        raise TimeTravelError(f"{text!r} matches {len(matches)} answers. Use the number from `list` instead.")
    raise TimeTravelError(f"No answer matches {text!r}. Run `list` to see the answers and their numbers.")


def timeline(engine: Any, thread_id: str) -> list[Step]:
    """Every saved step of one answer, oldest first (empty if the answer is unknown).

    A replay or a fork does not overwrite anything: it adds a new BRANCH. The original run is branch A, the next
    branch is B, and so on; `parent` says where each snapshot came from.
    """
    _need_saver(engine)
    steps: list[Step] = []
    by_id: dict[str, Step] = {}
    children: dict[str, int] = {}
    branch_of: dict[str, str] = {}
    for snapshot in reversed(list(engine.graph.get_state_history(_thread(thread_id)))):
        messages = snapshot.values.get("messages", [])
        checkpoint_id = str(snapshot.config["configurable"]["checkpoint_id"])
        parent_id = str((snapshot.parent_config or {}).get("configurable", {}).get("checkpoint_id", ""))
        if parent_id in branch_of and children.get(parent_id, 0) == 0:
            branch = branch_of[parent_id]
        else:
            branch = "A" if not branch_of else chr(ord("A") + len(set(branch_of.values())))
        children[parent_id] = children.get(parent_id, 0) + 1
        branch_of[checkpoint_id] = branch
        step = Step(
            step=int(snapshot.metadata.get("step", -1)),
            checkpoint_id=checkpoint_id,
            next=tuple(snapshot.next),
            created_at=str(snapshot.created_at or ""),
            wrote=_produced_by(str(snapshot.metadata.get("source", "")), by_id.get(parent_id)),
            messages=len(messages),
            last_message=" ".join(messages[-1].text.split())[:70] if messages else "",
            route=str(snapshot.values.get("route", "")),
            sources=len(snapshot.values.get("sources", [])),
            branch=branch,
            parent=parent_id,
        )
        by_id[checkpoint_id] = step
        steps.append(step)
    width = unique_prefix_length([step.checkpoint_id for step in steps])
    for step in steps:
        step.short_id = step.checkpoint_id[:width]
    return steps


def find_checkpoint(engine: Any, thread_id: str, which: str | int | None) -> str:
    """The checkpoint id for `which`.

    - None: the first real step (step 0), which is "before the search".
    - a step number: that step of the ORIGINAL run. (A replay adds a new branch with its own steps 1, 2, ..., so the
      same number can exist more than once; the oldest one is the original.)
    - a prefix of a checkpoint id, as printed by `show`: it must match exactly one checkpoint.
    """
    steps = timeline(engine, thread_id)
    if not steps:
        raise TimeTravelError(f"No snapshots for {thread_id!r}. Is the id right, and is CHECKPOINT_KEEP=all set?")
    if which is None:
        return next((s.checkpoint_id for s in steps if s.step == 0), steps[0].checkpoint_id)
    text = str(which).strip()
    if not text:
        raise TimeTravelError("Give a step number or the start of a checkpoint id (see `show`).")
    if text.lstrip("-").isdigit():
        by_number = [s for s in steps if str(s.step) == text]
        if by_number:
            return by_number[0].checkpoint_id
        raise TimeTravelError(f"There is no step {text}. Use `show` to see the step numbers.")
    by_prefix = [s for s in steps if s.checkpoint_id.startswith(text)]
    if len(by_prefix) == 1:
        return by_prefix[0].checkpoint_id
    if len(by_prefix) > 1:
        options = ", ".join(s.short_id for s in by_prefix[:5])
        raise TimeTravelError(f"{text!r} matches several checkpoints ({options}). Type more of the id.")
    raise TimeTravelError(f"No step or checkpoint matches {text!r}. Use `show` to see the step numbers.")


def retry(engine: Any, thread_id: str) -> EngineResult:
    """Carry on an answer that stopped half way, from the step that failed. A finished answer is returned unchanged."""
    _need_saver(engine)
    if not engine.graph.get_state(_thread(thread_id)).values:
        raise TimeTravelError(f"No snapshots for {thread_id!r}.")
    state = engine.graph.invoke(None, config=_thread(thread_id))
    return engine._outcome(state, thread_id)


def replay(engine: Any, thread_id: str, which: str | int | None = None) -> EngineResult:
    """Run the answer again from an earlier step (the later steps run again, as a new branch)."""
    _need_saver(engine)
    checkpoint_id = find_checkpoint(engine, thread_id, which)
    state = engine.graph.invoke(None, config=_thread(thread_id, checkpoint_id))
    return engine._outcome(state, thread_id, cleanup=False)


def fork(engine: Any, thread_id: str, question: str, which: str | int | None = None) -> EngineResult:
    """Like `replay`, but the question is replaced first: "what if the user had asked this?".

    Best from step 0 (before the search): from a later step the passages already found still belong to the old question.
    """
    _need_saver(engine)
    checkpoint_id = find_checkpoint(engine, thread_id, which)
    snapshot = engine.graph.get_state(_thread(thread_id, checkpoint_id))
    human = _last_human(snapshot.values)
    if human is None:
        raise TimeTravelError("That step has no question to change. Pick step 0 or later.")
    edited = engine.graph.update_state(snapshot.config, {"messages": [HumanMessage(content=question, id=human.id)]})
    edited["metadata"] = {"session_id": thread_id.split(":")[0]}
    state = engine.graph.invoke(None, config=edited)
    return engine._outcome(state, thread_id, cleanup=False)


def _short(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _load_engine() -> Any:
    from app.chatbot.deps import build_components

    components = build_components()
    for name, reason in components.missing.items():
        print(f"(not available: {name}: {reason})", file=sys.stderr)
    return components.engine


def _confirm(args: argparse.Namespace, what: str, thread: str) -> bool:
    print(f"Answer: {thread}")
    print(f"This {what} calls the AI again and runs tools again (tools with side effects run again too).")
    if args.yes:
        return True
    return input("Continue? [y/N] ").strip().lower() in ("y", "yes")


def _show_result(result: EngineResult) -> None:
    if result.pending is not None:
        print(f"Paused for approval: {result.answer}\n  approval id: {result.pending.approval_id}")
        return
    print(f"Answer: {result.answer}\nSources: {', '.join(s.source for s in result.sources) or '(none)'}")


_THREAD: dict[str, Any] = {
    "nargs": "?",
    "default": None,
    "help": "which answer: the # from `list` (1 = newest), the word latest, or an id (default: latest)",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.chat.timetravel", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="answers that have snapshots (newest first)")
    listing.add_argument("--session", help="only this chat's answers")
    commands.add_parser("show", help="the timeline of one answer").add_argument("thread", **_THREAD)
    for name, text in (("replay", "run an answer again from an earlier step"), ("fork", "replay with a new question")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("thread", **_THREAD)
        sub.add_argument("--from", dest="step", help="step number or checkpoint id prefix (default: step 0)")
        sub.add_argument("--yes", action="store_true", help="do not ask for confirmation")
        if name == "fork":
            sub.add_argument("--question", required=True, help="the new question")
    again = commands.add_parser("retry", help="carry on an answer that stopped half way")
    again.add_argument("thread", **_THREAD)
    again.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    return parser


def _print_list(engine: Any, session: str | None) -> None:
    everything = list_answers(engine)
    shown = [(n, a) for n, a in enumerate(everything, 1) if session is None or a.session_id == session]
    print(f"{'#':>3}  {'answer id':<44}{'status':<10}{'updated':<22}question")
    for number, a in shown:
        print(f"{number:>3}  {a.thread_id:<44}{a.status:<10}{a.updated[:19]:<22}{_short(a.question, 50)}")
    if shown:
        print(f"\n{len(shown)} answer(s). Use the # number (or the word latest) instead of the long id, e.g.:  show 1")
    else:
        print("No answers with snapshots. (Is CHECKPOINT_KEEP=all set?)")


def _print_timeline(engine: Any, thread_id: str) -> None:
    steps = timeline(engine, thread_id)
    if not steps:
        raise TimeTravelError(f"No snapshots for {thread_id!r}.")
    wide = max(len(s.short_id) for s in steps) + 2
    print(
        f"{'step':>4} {'br':<3}{'checkpoint':<{wide}}{'ran':<18}{'next':<16}"
        f"{'msgs':>4} {'src':>3}  {'route':<9}last message"
    )
    for s in steps:
        ran = ",".join(s.wrote) or "(input)"
        print(
            f"{s.step:>4} {s.branch:<3}{s.short_id:<{wide}}{ran:<18}"
            f"{','.join(s.next) or '(done)':<16}{s.messages:>4} "
            f"{s.sources:>3}  {s.route:<9}{s.last_message}"
        )


def _run(args: argparse.Namespace, engine: Any) -> None:
    if args.command == "list":
        _print_list(engine, args.session)
        return
    thread = resolve_answer(engine, args.thread)
    if args.command == "show":
        _print_timeline(engine, thread)
    elif _confirm(args, args.command, thread):
        if args.command == "retry":
            _show_result(retry(engine, thread))
        elif args.command == "replay":
            _show_result(replay(engine, thread, args.step))
        else:
            _show_result(fork(engine, thread, args.question, args.step))


def main(argv: Sequence[str] | None = None, engine: Any = None) -> int:
    """The command line. `engine` can be passed in (tests do); otherwise the real one is built from `.env`."""
    args = _build_parser().parse_args(argv)
    try:
        _run(args, engine if engine is not None else _load_engine())
    except TimeTravelError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
