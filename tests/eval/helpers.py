"""Shared helpers for the evaluation tests: a small report, page caches in a temporary folder, a scripted judge."""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.agents.research.llm import Throttle
from app.tools.cache import DiskCache
from eval.judge import Judge
from eval.pages import PageTexts, page_key

URL = "https://example.org/{}"


def report() -> dict:
    return {
        "report_id": "r-eval",
        "title": "EV report",
        "topic": "Electric two-wheelers",
        "sections": [
            {"section_id": "s1", "index": 1, "title": "Sales",
             "text": "Sales rose 40% in 2025 [1, 2]. Ola leads the market [1]."},
            {"section_id": "s2", "index": 2, "title": "Policy",
             "text": "The FAME subsidy ended in March [3]. Prices fell [9]."},
            {"section_id": "s3", "index": 3, "title": "Outlook",
             "text": "No reliable information found for this section."},
        ],
        "sources": [
            {"id": n, "url": URL.format(n), "title": f"Source {n}", "status": "verified"} for n in (1, 2, 3, 4)
        ],
    }  # fmt: skip


def pages(tmp_path: Path, texts: dict[int, str]) -> PageTexts:
    cache = DiskCache(tmp_path / "pages", ttl_hours=1e6, mode="readwrite")
    for n, text in texts.items():
        cache.put(page_key(URL.format(n)), {"status": "ok", "text": text})
    return PageTexts(caches=[("eval cache", cache)], fetch=None)


def judge(model, tmp_path: Path, **kwargs) -> Judge:
    return Judge(llm=model, model_name="fake/judge", cache_dir=tmp_path / "judge", throttle=Throttle(0), **kwargs)


def numbered(prompt: str) -> list[int]:
    """The numbers of the sentences listed after "Sentences:" in a citation prompt."""
    tail = prompt.split("Sentences:\n", 1)[1]
    return [int(n) for n in re.findall(r"^(\d+)\. ", tail, flags=re.M)]


def all_yes(prompt: str) -> str:
    return json.dumps({"verdicts": [{"n": n, "verdict": "yes", "reason": "Stated."} for n in numbered(prompt)]})
