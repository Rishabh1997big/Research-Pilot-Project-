"""RA11 (tracker T16): the compiler. Turns the sections' raw [S#] text into the exported report JSON (spec 3.6).

A pure function of the state (no I/O), so it runs again after verification and after every change request:
- Sections in outline order; index = 1-based position.
- Display numbers [1], [2]... are given to sources in order of FIRST appearance across the sections. Adjacent
  markers stay separate brackets, sorted and de-duplicated: [S5][S2] -> [1][2].
- A marker of an unknown source is removed (warning unknown_marker); a marker of a broken source is removed too.
  A sentence left without any marker is removed, so no claim is shown without a source (rule R2).
- Only cited sources are listed: id (display number), url (final canonical URL), title (page title, else domain),
  domain, accessed_at (the date the page was read), status (unverified until the verifier says verified or broken).
- Sections without evidence carry a fixed text and no markers: no_info, failed, skipped.
- Report warnings: "section sN: <reason>" per section warning, and "diversity: <domain> supplies N% of sources"
  when one site passes max_domain_share_report.
- content_hash per section is the hash of its RAW [S#] text, so renumbering never changes it.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from app.agents.research.config import ResearchConfig
from app.agents.research.errors import E_INTERNAL, ResearchError, new_ref
from app.agents.research.export import validate_report_json
from app.agents.research.prompts import FAILED_TEXT, NO_INFO_TEXT, SKIPPED_TEXT
from app.agents.research.text import N_MARKERS, paragraphs, sentences, source_ids, strip_footnotes, strip_markers

logger = logging.getLogger(__name__)

FIXED_BY_STATUS = {"no_info": NO_INFO_TEXT, "failed": FAILED_TEXT, "skipped": SKIPPED_TEXT}
WARNING_TEXT = {
    "single_source": "based on a single source",
    "weak_support": "some claims are only partly supported by their sources",
    "no_reliable_information": "no reliable information found",
    "search_unavailable": "web search was unavailable",
    "writer_failed": "the section could not be written",
    "section_error": "the section could not be written",
    "budget_exceeded": "research stopped early because the time or cost limit was reached",
    "verification_failed": "verification found unsupported claims",
    "long_quote_trimmed": "a long quotation was shortened",
    "unknown_marker": "a citation to an unknown source was removed",
    "llm_unavailable": "the language model was unavailable",
}
REPORT_LEVEL_WARNINGS = ("budget_", "verification_", "kb_")
METRIC_KEYS = ("latency_s", "llm_calls", "input_tokens", "output_tokens", "searches", "fetches", "pages_ok")


def compile_report(state: dict[str, Any], config: ResearchConfig, now: str | None = None) -> dict[str, Any]:
    sources: dict[str, dict] = state.get("sources", {})
    usable = {sid for sid, s in sources.items() if s.get("status") != "broken"}
    numbers: dict[str, int] = {}  # source id -> display number, in order of first appearance
    report_sections: list[dict] = []
    warnings: list[str] = []

    for index, item in enumerate(state.get("outline", []), start=1):
        section_id = item["section_id"]
        section = state.get("sections", {}).get(section_id) or {}
        status = section.get("status", "skipped")
        section_warnings = list(dict.fromkeys(section.get("warnings", [])))
        if status in FIXED_BY_STATUS or not section.get("raw_text", "").strip():
            status = status if status in FIXED_BY_STATUS else "skipped"
            text = FIXED_BY_STATUS[status]
        else:
            text, unknown = renumber(section["raw_text"], usable, numbers)
            if unknown and "unknown_marker" not in section_warnings:
                section_warnings.append("unknown_marker")
            if not text:
                text, status = FAILED_TEXT, "failed"
        for warning in section_warnings:
            code = warning.split(":", 1)[0]
            if code not in ("dropped_claims", "drop_reasons"):
                warnings.append(f"section {section_id}: {WARNING_TEXT.get(code, code.replace('_', ' '))}")
        report_sections.append(
            {
                "section_id": section_id,
                "index": index,
                "title": item["title"],
                "text": text,
                "status": status,
                "warnings": section_warnings,
                "content_hash": section.get("content_hash", ""),
                "word_count": len(N_MARKERS.sub("", text).split()),
            }
        )

    report_sources = [
        _report_source(sources[sid], number) for sid, number in sorted(numbers.items(), key=lambda kv: kv[1])
    ]

    domains = Counter(s["domain"] for s in report_sources if s["domain"])
    if len(report_sources) > 1 and domains:
        domain, count = domains.most_common(1)[0]
        share = count / len(report_sources)
        if share > config.max_domain_share_report:
            warnings.append(f"diversity: {domain} supplies {round(share * 100)}% of sources")
    warnings += [w for w in state.get("warnings", []) if w.startswith(REPORT_LEVEL_WARNINGS)]

    metrics = state.get("metrics", {})
    return {
        "report_id": state["run_id"],
        "title": state.get("title") or state.get("clean_topic") or state.get("topic", ""),
        "topic": state.get("clean_topic") or state.get("topic", ""),
        "version": state.get("version", 0),
        "status": state.get("status", ""),
        "updated_at": now or datetime.now(UTC).isoformat(timespec="seconds"),
        "sections": report_sections,
        "sources": report_sources,
        "removed_sources": list(state.get("removed_sources", [])),
        "verification": state.get("verification") or {"enabled": config.verify_enabled},
        "warnings": list(dict.fromkeys(warnings)),
        "metrics": {key: metrics[key] for key in METRIC_KEYS if key in metrics},
    }


def renumber(raw_text: str, usable: set[str], numbers: dict[str, int]) -> tuple[str, bool]:
    """(display text, whether a marker was removed). Display numbers are assigned in `numbers` on first appearance.
    A paragraph is kept only while it still holds a cited sentence."""
    removed = False
    out: list[str] = []
    for paragraph in paragraphs(strip_footnotes(raw_text)):
        kept: list[str] = []
        cited = False
        for sentence in sentences(paragraph):
            ids = source_ids(sentence)
            if not ids:
                kept.append(strip_footnotes(sentence))  # a connective sentence without a claim
                continue
            valid = [i for i in ids if i in usable]
            removed = removed or len(valid) < len(ids)
            if not valid:
                continue  # a claim whose sources are all gone is removed
            for source_id in valid:
                numbers.setdefault(source_id, len(numbers) + 1)
            kept.append(_numbered(strip_footnotes(strip_markers(sentence)), sorted({numbers[i] for i in valid})))
            cited = True
        if cited:
            out.append(" ".join(kept))
    return "\n\n".join(out), removed


def _report_source(source: dict, number: int) -> dict:
    status = source.get("status", "fetched")
    return {
        "id": number,
        "url": source["url"],
        "title": source.get("title") or source.get("domain") or source["url"],
        "domain": source.get("domain", ""),
        "accessed_at": str(source.get("fetched_at", ""))[:10],
        "status": "unverified" if status == "fetched" else status,
    }


def _numbered(text: str, numbers: list[int]) -> str:
    markers = "".join(f"[{n}]" for n in numbers)
    if text.endswith("..."):
        return f"{text} {markers}"
    if text.endswith((".", "!", "?")):
        return f"{text[:-1].rstrip()} {markers}{text[-1]}"
    return f"{text} {markers}"


def checked_report(state: dict[str, Any], config: ResearchConfig, now: str | None = None) -> dict[str, Any]:
    """compile_report() validated against the contract; a broken contract is a bug: E_INTERNAL, never shipped."""
    report = compile_report(state, config, now=now)
    problems = validate_report_json(report)
    if problems:
        ref = new_ref()
        logger.error("Compiled report for run %s breaks the contract [ref %s]: %s", state.get("run_id"), ref, problems)
        raise ResearchError(E_INTERNAL)
    return report


def compile_node(state: dict, deps: Any) -> dict:
    """Graph node: the compiled report (finalize sets its final status and version), after removing facts that two
    sections both state (nodes/dedupe.py; only from the sections this pass wrote)."""
    from app.agents.research.nodes.dedupe import dedupe_sections

    deduped = dedupe_sections(state)
    merged = {**state, "sections": {**state.get("sections", {}), **deduped}} if deduped else state
    update: dict[str, Any] = {
        "report": checked_report(merged, deps.config, now=deps.clock.now().isoformat(timespec="seconds"))
    }
    if deduped:
        update["sections"] = deduped
    return update
