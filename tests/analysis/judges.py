"""Fake AI judges for the analysis tests: a FakeChatModel (tests/chatbot/fakes.py) answering by a rule."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.chatbot.kb.schema import cited_source_ids
from tests.chatbot.fakes import FakeChatModel

BATCH_SECTION = re.compile(r'^Section (\S+) "', re.M)
SINGLE_TITLE = re.compile(r'^Section "(.*)": <<<', re.M)
QUOTED = re.compile(r"<<<(.*?)>>>", re.S)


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
    id in a batch prompt and the section title in a one-section prompt (the only name that prompt has). Like a good
    model, it names the sources the section cites as evidence (or `evidence` when given); a section citing nothing is
    called "neutral"."""

    def answer(label: str, text: str, **extra) -> dict:
        ids = cited_source_ids(text) if evidence is None else evidence
        return judgement(label if ids or evidence is not None else "neutral", evidence=ids, **extra)

    def respond(prompt: str) -> dict:
        ids = BATCH_SECTION.findall(prompt)
        texts = QUOTED.findall(prompt)
        pick = label_for or (lambda _sid: "positive")
        if "SEVERAL sections" in prompt:
            return {"sections": [answer(pick(sid), text, section_id=sid) for sid, text in zip(ids, texts, strict=True)]}
        title = SINGLE_TITLE.search(prompt)
        return answer(pick(title.group(1) if title else ""), texts[-1] if texts else "")

    return JudgeModel(respond=respond)


SOURCE_ID = re.compile(r'^Source (\d+) "', re.M)


def source_judge(label_for: Callable[[int], str] | None = None) -> JudgeModel:
    """Answers the per-source prompt: one entry for every "Source N" in it; `label_for(N)` picks the label."""

    def respond(prompt: str) -> dict:
        pick = label_for or (lambda _n: "neutral")
        ids = [int(n) for n in SOURCE_ID.findall(prompt)]
        return {"sources": [{"source_id": n, "label": pick(n), "justification": f"Source {n}."} for n in ids]}

    return JudgeModel(respond=respond)


SECTION_IN_RECOMMENDATIONS = re.compile(r'^Section (\S+) "[^"\n]*" \(sentiment: [a-z ]+\): <<<(.*?)>>>', re.M | re.S)


def full_judge(label_for: Callable[[str], str] | None = None) -> JudgeModel:
    """Answers every analysis prompt (sections, sources, overall, recommendations) with valid, linked answers."""
    sections = section_judge(label_for)
    sources = source_judge()

    def respond(prompt: str) -> Any:
        if "SEVERAL sections" in prompt or "ONE section" in prompt:
            return sections.respond(prompt)
        if "how each source is used" in prompt:
            return sources.respond(prompt)
        if "overall label is already decided" in prompt:
            return {"justification": "The sections mostly point the same way."}
        if "into recommendations" in prompt:
            items = []
            for sid, text in SECTION_IN_RECOMMENDATIONS.findall(prompt):
                ids = cited_source_ids(text)
                if ids:
                    items.append(
                        {"kind": "takeaway", "text": f"Point from {sid}.", "section_ids": [sid], "source_ids": ids}
                    )
                items.append(
                    {"kind": "next_step", "text": f"Check {sid} again.", "section_ids": [sid], "source_ids": []}
                )
            return {"recommendations": items}
        return "{}"  # a retry note

    return JudgeModel(respond=respond)


GOOD_WORDS = ("rose", "grew", "gain", "improv", "stieg", "増", "kept")
BAD_WORDS = ("fell", "declin", "loss", "worse", "returned", "sank", "減")


def lexicon_judge() -> JudgeModel:
    """Like full_judge, but each section's label follows its words: good and bad words -> mixed, only good -> positive,
    only bad -> negative, neither -> neutral. Lets the flow's results depend on the report text."""
    base = full_judge()

    def label_of(text: str) -> str:
        good = any(w in text.lower() for w in GOOD_WORDS)
        bad = any(w in text.lower() for w in BAD_WORDS)
        return {(True, True): "mixed", (True, False): "positive", (False, True): "negative"}.get((good, bad), "neutral")

    def respond(prompt: str) -> Any:
        if "ONE section" in prompt:
            text = QUOTED.findall(prompt)[-1]
            ids = cited_source_ids(text)
            return judgement(label_of(text) if ids else "neutral", evidence=ids)
        if "SEVERAL sections" in prompt:
            pairs = zip(BATCH_SECTION.findall(prompt), QUOTED.findall(prompt), strict=True)
            return {"sections": [judgement(label_of(t), evidence=cited_source_ids(t), section_id=s) for s, t in pairs]}
        return base.respond(prompt)

    return JudgeModel(respond=respond)
