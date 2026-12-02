"""E6/E7: a free stand-in judge for the fast "plumbing" mode (--fake): it answers every evaluation prompt with valid
JSON, so a whole run can be checked in seconds without keys or network. Its numbers mean nothing."""

from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class PlumbingJudge(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "plumbing-judge"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        prompt = str(messages[-1].content)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply(prompt)))])

    @staticmethod
    def reply(prompt: str) -> str:
        if "Sentences:\n" in prompt:  # citation support
            ids = re.findall(r"^(\d+)\. ", prompt.split("Sentences:\n", 1)[1], flags=re.M)
            return json.dumps({"verdicts": [{"n": int(n), "verdict": "yes", "reason": "stand-in"} for n in ids]})
        if "structure and readability" in prompt:
            grade = {"score": 4, "reason": "stand-in"}
            return json.dumps({"order": grade, "clarity": grade, "no_repetition": grade, "focus": grade})
        if "Aspects:\n" in prompt:  # coverage
            aspects = re.findall(r"^- (.+)$", prompt.split("Aspects:\n", 1)[1].split("\n\n", 1)[0], flags=re.M)
            return json.dumps({"aspects": [{"aspect": a, "covered": True, "evidence": ""} for a in aspects]})
        if "evaluate one answer of a chatbot" in prompt:
            n = len(re.findall(r"^\d+\. ", prompt.split("Excerpts:\n", 1)[-1], flags=re.M))
            return json.dumps({"answer_claims": [{"claim": "stand-in", "supported": True}], "relevancy": 4,
                               "excerpts": [{"n": i, "useful": i == 1} for i in range(1, n + 1)],
                               "reference_statements": [{"statement": "stand-in", "in_excerpts": True}]})  # fmt: skip
        return "{}"
