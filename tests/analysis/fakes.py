"""Fake AI models for the analysis tests (no network, no keys)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field, PrivateAttr

from tests.chatbot.fakes import FakeChatModel

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPORTS = sorted(
    [*(ROOT / "eval" / "fixtures" / "reports").glob("*.json"), *(ROOT / "contracts" / "samples").glob("*.json")]
)


def load_json(name: str) -> dict:
    for path in FIXTURE_REPORTS:
        if path.stem == name:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data.get("report", data)
    raise FileNotFoundError(name)


class ScriptedModel(FakeChatModel):
    """Gives the scripted replies in order (then repeats the last one)."""

    replies: list[str] = Field(default_factory=list)

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        text = self.replies[min(len(self.calls), len(self.replies)) - 1]
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


class RuleModel(FakeChatModel):
    """Answers with `rule(prompt)`, where prompt is the last message's text. Safe for parallel calls."""

    rule: Callable[[str], str] = Field(default=lambda prompt: "{}")
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        with self._lock:
            self.calls.append(list(messages))
        reply = self.rule(str(messages[-1].content))
        if isinstance(reply, Exception):
            raise reply
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=reply))])

    def prompts(self) -> list[str]:
        return [str(call[-1].content) for call in self.calls]


def verdict(
    label: str = "positive", evidence: list[int] | None = None, confidence: float = 0.8, why: str = "Why."
) -> str:
    return json.dumps(
        {"label": label, "confidence": confidence, "justification": why, "evidence_source_ids": evidence or []}
    )
