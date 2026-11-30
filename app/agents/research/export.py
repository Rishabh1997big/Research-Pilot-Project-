"""RA11 / RA16: the exported report JSON (spec 3.6, frozen in the Report Contract) and its validator.

    report = to_report_json(state, config)      # the contract dict; raises ResearchError(E_INTERNAL) if invalid
    problems = validate_report_json(report)     # [] when every rule of the contract holds

Contract rules checked by validate_report_json():
- report_id matches ^[A-Za-z0-9_-]{1,64}$; title is not empty.
- at least one section; section ids look like s1, s2 and are unique; indexes are 1..N; every text is non-empty.
- citation markers are numeric only ([1], [2][3]), never [S#]; every [n] is a source id; every source is cited.
- source ids are 1..N without gaps; status is verified, unverified or broken; a broken source is never in sources
  (it goes to removed_sources).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.agents.research.config import ResearchConfig
from app.agents.research.text import N_MARKERS, S_ID
from app.kb.schema import REPORT_ID_PATTERN

logger = logging.getLogger(__name__)

SOURCE_STATUSES = {"verified", "unverified", "broken"}
KB_TIMEOUT_S = 20
KB_RETRIES = 2
SECTION_ID = re.compile(r"^s\d+$")


def to_report_json(state: dict[str, Any], config: ResearchConfig, now: str | None = None) -> dict[str, Any]:
    """The report JSON of a run's state; raises ResearchError(E_INTERNAL) (logged with a ref) if it breaks the
    contract, so a broken report is never shipped."""
    from app.agents.research.nodes.compile import checked_report  # compile imports this module

    return checked_report(state, config, now=now)


def deliver_to_kb(
    report: dict[str, Any],
    config: ResearchConfig,
    *,
    ingest: Callable[[Any], Any] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, str]:
    """RA16: send the WHOLE report to the chatbot's knowledge base. (delivered, code).

    kb_mode "inprocess" calls app.kb.ingest.ingest_report with the report validated as the chatbot's Report model;
    "http" sends PUT {kb_url}/api/reports/{report_id} (timeout 20 s, 2 retries, X-API-Key when configured); "off"
    does nothing. A failure is reported, never raised: delivery problems must not fail a run."""
    if config.kb_mode == "off":
        return True, "off"
    if config.kb_mode == "inprocess":
        try:
            from app.kb.schema import Report

            ingest = ingest or _default_ingest()
            ingest(Report.model_validate(report))
            return True, "kb_delivered"
        except ImportError:
            return False, "kb_unavailable"
        except Exception as exc:
            logger.warning("In-process KB delivery of %s failed: %s", report.get("report_id"), type(exc).__name__)
            return False, "kb_delivery_failed"

    url = f"{config.kb_url.rstrip('/')}/api/reports/{report['report_id']}"
    headers = {"X-API-Key": config.kb_api_key} if config.kb_api_key else {}
    for attempt in range(1 + KB_RETRIES):
        try:
            if client is not None:
                response = client.put(url, json=report, headers=headers, timeout=KB_TIMEOUT_S)
            else:
                response = httpx.put(url, json=report, headers=headers, timeout=KB_TIMEOUT_S)
            if response.status_code < 300:
                return True, "kb_delivered"
            logger.warning("KB delivery of %s answered HTTP %s", report.get("report_id"), response.status_code)
        except httpx.HTTPError as exc:
            logger.warning("KB delivery of %s failed: %s", report.get("report_id"), type(exc).__name__)
        if attempt < KB_RETRIES:
            sleep(2**attempt)
    return False, "kb_delivery_failed"


def _default_ingest() -> Callable[[Any], Any]:
    """The chatbot's knowledge base (app/chatbot/bridge.py): checks the report, saves it with its sections and links."""
    from app.chatbot.bridge import ingest_research_report

    return ingest_research_report


def sections_for_analysis(report: dict[str, Any]) -> list[dict[str, Any]]:
    """RA16: the analysis agent's input. Plain section text without [n] markers, plus the cited source numbers and
    URLs, so the analysis agent never parses citations itself."""
    urls = {source["id"]: source["url"] for source in report.get("sources", [])}
    out = []
    for section in report.get("sections", []):
        numbers = list(dict.fromkeys(int(n) for n in N_MARKERS.findall(section["text"])))
        text = re.sub(r"\s*\[\d+\]", "", section["text"])
        out.append(
            {
                "section_id": section["section_id"],
                "title": section["title"],
                "text_plain": text,
                "source_ids": numbers,
                "urls": [urls[n] for n in numbers if n in urls],
            }
        )
    return out


def validate_report_json(report: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    if not re.match(REPORT_ID_PATTERN, str(report.get("report_id", ""))):
        problems.append("report_id is missing or invalid")
    if not str(report.get("title", "")).strip():
        problems.append("title is empty")

    sections = report.get("sections") or []
    if not sections:
        problems.append("the report has no sections")
    ids = [s.get("section_id") for s in sections]
    if len(set(ids)) != len(ids):
        problems.append("section ids are not unique")
    if any(not SECTION_ID.match(str(i)) for i in ids):
        problems.append("a section id is not of the form s1, s2, ...")
    if [s.get("index") for s in sections] != list(range(1, len(sections) + 1)):
        problems.append("section indexes are not 1..N in order")

    sources = report.get("sources") or []
    source_ids = [s.get("id") for s in sources]
    if source_ids != list(range(1, len(sources) + 1)):
        problems.append("source ids are not 1..N in order")
    for source in sources:
        if source.get("status") not in SOURCE_STATUSES:
            problems.append(f"source {source.get('id')} has an invalid status")
        elif source.get("status") == "broken":
            problems.append(f"source {source.get('id')} is broken but still listed")
        if not str(source.get("url", "")).startswith(("http://", "https://")):
            problems.append(f"source {source.get('id')} has no valid url")

    cited: set[int] = set()
    for section in sections:
        text = str(section.get("text", ""))
        if not text.strip():
            problems.append(f"section {section.get('section_id')} has an empty text")
        if S_ID.search(text):
            problems.append(f"section {section.get('section_id')} still has [S#] markers")
        for number in (int(n) for n in N_MARKERS.findall(text)):
            cited.add(number)
            if number not in source_ids:
                problems.append(f"section {section.get('section_id')} cites [{number}], which is not a source")
    uncited = [i for i in source_ids if i not in cited]
    if uncited:
        problems.append(f"sources {uncited} are never cited")
    return problems
