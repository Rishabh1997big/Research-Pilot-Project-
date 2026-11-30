"""Fake AI judges for the analysis tests: a FakeChatModel (tests/chatbot/fakes.py) answering by a rule."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from tests.chatbot.fakes import FakeChatModel

BATCH_SECTION = re.compile(r'^Section (\S+) "', re.M)
SINGLE_TITLE = re.compile(r'^Section "(.*)": <<<', re.M)


class JudgeModel(FakeChatModel):
    """Answers with `respond(prompt)`, where prompt is the text of the last human message (the analysis prompt or,
    on a retry, the retry note). `self.prompts` lists the analysis prompts it was sent (retry notes excluded)."""

    respond: Callable[[str], Any] = lambda prompt: "{}"

    @property
    def prompts(self) -> list[str]:
        return [str(call[1].content) for call in self.calls]

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.calls.append(list(messages))
        reply = self.respond(str(messages[-1].content))
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


def judgement(label: str = "positive", confidence: float = 0.8, evidence: list[int] | None = None, **extra) -> dict:
    return {
        "label": label,
        "confidence": confidence,
        "justification": f"Judged {label}.",
        "evidence_source_ids": [1] if evidence is None else evidence,
    } | extra


def section_judge(label_for: Callable[[str], str] | None = None, evidence: list[int] | None = None) -> JudgeModel:
    """Answers both the one-section and the batch prompt. `label_for(key)` picks the label, where key is the section
    id in a batch prompt and the section title in a one-section prompt (the only name that prompt has)."""

    def respond(prompt: str) -> dict:
        ids = BATCH_SECTION.findall(prompt)
        pick = label_for or (lambda _sid: "positive")
        if "SEVERAL sections" in prompt:
            return {"sections": [judgement(pick(sid), evidence=evidence, section_id=sid) for sid in ids]}
        title = SINGLE_TITLE.search(prompt)
        return judgement(pick(title.group(1) if title else ""), evidence=evidence)

    return JudgeModel(respond=respond)


SOURCE_ID = re.compile(r'^Source (\d+) "', re.M)


def source_judge(label_for: Callable[[int], str] | None = None) -> JudgeModel:
    """Answers the per-source prompt: one entry for every "Source N" in it; `label_for(N)` picks the label."""

    def respond(prompt: str) -> dict:
        pick = label_for or (lambda _n: "neutral")
        ids = [int(n) for n in SOURCE_ID.findall(prompt)]
        return {"sources": [{"source_id": n, "label": pick(n), "justification": f"Source {n}."} for n in ids]}

    return JudgeModel(respond=respond)
