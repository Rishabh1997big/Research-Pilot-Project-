"""Human in the loop: pause an answer before a tool runs so a person can approve or deny it (off by default).

Tools listed in TOOL_APPROVAL stop at an `approve` step (LangGraph `interrupt`); the checkpoints hold the paused
answer. Approving runs the tool and the answer continues; denying skips it and the AI answers without it.

    generate --(asked for a listed tool)--> approve --(approved)--> tools --> generate --> END
                                               +--(denied)--> generate (told the tool was not run) --> END

If several tools are requested at once and any is listed, the person decides for the whole batch. A denial is not an
error: every requested call gets a reply saying it was not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph import END
from langgraph.prebuilt import tools_condition
from langgraph.types import Command, interrupt

from app.chatbot.models import PendingApproval, ToolRequest

DECLINED = (
    "The user declined to run this tool, so it was NOT run and there is no result. "
    "Answer without it, and say clearly that the action was not carried out."
)

DENIED_ANSWER = "Not approved. The tool was not run."


def tool_requests(message: AnyMessage) -> list[dict[str, Any]]:
    """The tool calls the AI asked for in `message` (an empty list for any other message)."""
    return list(getattr(message, "tool_calls", None) or [])


def needs_approval(message: AnyMessage, names: Iterable[str]) -> bool:
    """True if `message` asks for at least one tool whose name is in `names`."""
    wanted = set(names)
    return any(call["name"] in wanted for call in tool_requests(message))


def route_after_generate(names: frozenset[str]) -> Callable[[Any], str]:
    """The fork after the AI has written a message: approve (a listed tool), tools (any other tool) or END.

    Built on LangGraph's own `tools_condition`, so the only difference from the classic fork is the extra "approve".
    """

    def route(state: Any) -> str:
        target = tools_condition(state)
        if target == "tools" and needs_approval(state["messages"][-1], names):
            return "approve"
        return str(target)

    return route


def approve_node(state: Any) -> Command[str]:
    """Graph step: pause, show the person what the AI wants to run, and continue according to their answer."""
    last = state["messages"][-1]
    calls = tool_requests(last)
    question = next((m.text for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), "")
    decision = interrupt({"question": question, "tool_calls": [{"name": c["name"], "args": c["args"]} for c in calls]})
    if decision:
        return Command(goto="tools")
    declined: list[AnyMessage] = [ToolMessage(content=DECLINED, tool_call_id=c["id"], name=c["name"]) for c in calls]
    declined.append(AIMessage(content=DENIED_ANSWER))
    return Command(goto=END, update={"messages": declined})


def wire(builder: Any, names: frozenset[str], finish: str = END) -> None:
    """Add the approval step to the flow chart (called by the engine when TOOL_APPROVAL lists tools).

    Replaces the classic fork `generate -> tools_condition` with one that can also go to `approve`. The edge back from
    `tools` to `generate` is the same as before. `finish` is where an answer goes when no tool is needed (END, or the
    guardrail step when that is switched on).
    """
    builder.add_node("approve", approve_node, destinations=("tools", "generate", END))
    builder.add_conditional_edges(
        "generate", route_after_generate(names), {"approve": "approve", "tools": "tools", END: finish}
    )
    builder.add_edge("tools", "generate")


def pending_from(approval_id: str, payload: Any) -> PendingApproval:
    """Turn what `interrupt` handed out into the object the API returns."""
    data = payload if isinstance(payload, dict) else {}
    return PendingApproval(
        approval_id=approval_id,
        question=str(data.get("question", "")),
        tool_calls=[ToolRequest(**call) for call in data.get("tool_calls", [])],
    )


def describe(pending: PendingApproval) -> str:
    """The sentence shown in place of an answer while the answer is paused."""
    actions = ", ".join(
        f"{call.name}({', '.join(f'{k}={v!r}' for k, v in call.args.items())})" for call in pending.tool_calls
    )
    return f"I need your approval before running: {actions}. Approve or deny it to continue."
