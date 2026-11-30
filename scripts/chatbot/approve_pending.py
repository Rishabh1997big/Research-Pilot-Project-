"""Approve or deny answers that are waiting for your permission.  Run:  uv run python scripts/approve_pending.py

When TOOL_APPROVAL lists a tool (for example calculator), the chat pauses with "I need your approval before
running ...". The chat page has no approve/deny buttons yet, so this script does the job for you:

    1. Ask something that needs the tool in the chat page, e.g.  what is 25 * 4?
    2. In another terminal run:  uv run python scripts/approve_pending.py
    3. It shows what is waiting and asks  Approve? [y/n]
    4. Reload the chat page: the finished answer is there.

Options:   --approve / --deny   decide without asking     --url http://127.0.0.1:8000   where the app is running
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any


def call(base: str, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    """One request to the running app. Returns (status code, parsed JSON or None)."""
    request = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, (json.loads(raw) if raw else None)


def waiting_answers(base: str) -> list[tuple[str, dict[str, Any]]]:
    """Every (chat id, waiting answer) in the app."""
    status, sessions = call(base, "GET", "/api/sessions")
    if status != 200:
        raise SystemExit(f"Could not list the chats (status {status}). Is the app running at {base}?")
    found: list[tuple[str, dict[str, Any]]] = []
    for session in sessions:
        status, pending = call(base, "GET", f"/api/sessions/{session['id']}/approvals")
        found.extend((session["id"], item) for item in (pending if status == 200 else []))
    return found


def describe(item: dict[str, Any]) -> str:
    tools = ", ".join(
        f"{call['name']}({', '.join(f'{k}={v!r}' for k, v in call['args'].items())})" for call in item["tool_calls"]
    )
    return f'  You asked: "{item["question"]}"\n  The AI wants to run: {tools}'


def decide(base: str, session_id: str, item: dict[str, Any], approved: bool) -> None:
    status, result = call(
        base, "POST", f"/api/sessions/{session_id}/approvals/{item['approval_id']}", {"approved": approved}
    )
    if status != 200:
        print(f"  Could not decide it (status {status}): {result and result.get('detail')}")
        return
    if result["pending"] is not None:
        print("  Done, but the AI now wants to run another tool. Run this script again to decide that one.")
        return
    answer = result["assistant_message"]["content"]
    print(f"  {'APPROVED' if approved else 'DENIED'}. The answer is now in the chat:\n  {answer}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="where the app is running")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--approve", action="store_true", help="approve everything that is waiting, without asking")
    choice.add_argument("--deny", action="store_true", help="deny everything that is waiting, without asking")
    args = parser.parse_args(argv)
    base = args.url.rstrip("/")

    waiting = waiting_answers(base)
    if not waiting:
        print("Nothing is waiting for approval.")
        print("(Ask something like 'what is 25 * 4?' in the chat first, with TOOL_APPROVAL=calculator in .env.)")
        return 0
    print(f"{len(waiting)} answer(s) waiting for approval:\n")
    for number, (session_id, item) in enumerate(waiting, 1):
        print(f"[{number}] chat {session_id[:8]}…\n{describe(item)}")
        if args.approve or args.deny:
            approved = args.approve
        else:
            approved = input("  Approve? [y/n] ").strip().lower() in ("y", "yes")
        decide(base, session_id, item, approved)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
