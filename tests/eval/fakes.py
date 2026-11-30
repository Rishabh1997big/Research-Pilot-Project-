"""Fake AI models for the evaluation tests (no network, no keys)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field, PrivateAttr

from tests.chatbot.fakes import FakeChatModel


class RuleModel(FakeChatModel):
    """Answers with `rule(prompt)` (the last message's text); an Exception returned by the rule is raised."""

    rule: Callable[[str], Any] = Field(default=lambda prompt: "{}")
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


class ScriptedModel(RuleModel):
    """Gives the scripted replies in order (then repeats the last one)."""

    replies: list[Any] = Field(default_factory=list)

    def model_post_init(self, context: Any) -> None:
        self.rule = lambda prompt: self.replies[min(len(self.calls), len(self.replies)) - 1]
