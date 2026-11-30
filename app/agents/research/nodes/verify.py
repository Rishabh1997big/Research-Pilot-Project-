"""RA12 (tracker T17): the verifier. Runs only when config.verify_enabled (the v1/v2 switch of the evaluation).

For the sections in sections_to_verify (all of them after a full run, only the changed ones after a change request):
1. URL check of the cited sources (tools/urlcheck.py). A broken source (404, 410, gone) is removed from every
   section's citations (a sentence left without a marker is dropped), listed in removed_sources with reason
   broken_link, and marked broken. A blocked answer counts as ok: every registered source was read in this run.
2. Cheap pre-check per claim: every number in the sentence must be in the cited passages; else "no", no LLM call.
3. One LLM call per section judges the remaining claims against their cited passages: yes, partial or no.
4. Fix loop: yes keeps the claim; partial keeps it with the warning weak_support; no first tries to re-cite (another
   passage of the section that contains all the sentence's numbers, confirmed by a second LLM call), else the
   sentence is dropped. When more than 40% of a section's claims were dropped, or no supported claim is left, and
   fix_rounds < max_fix_rounds, the section is researched and written again once ("Focus on facts that the sources
   state explicitly.", weak and broken URLs excluded) and verified again. Still failing: the supported sentences
   stay, status weak (or the no-info text), warning verification_failed.
5. Source statuses: verified (URL ok and at least one "yes" claim cites it), unverified (blocked or timeout, or only
   partial support), broken. The verification summary counts claims_total, supported, partial and dropped.
At most 2 LLM calls per section per pass. Cancellation and the time budget are honoured: out of time, the remaining
sections are skipped (warning verification_incomplete) and their sources stay unverified. A verifier LLM that fails
leaves the claims unchecked (warning verification_incomplete); the report still completes.
"""

from __future__ import annotations

import contextvars
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from langchain_core.messages import HumanMessage

from app.agents.research import events
from app.agents.research.deps import Deps
from app.agents.research.errors import BudgetExceeded, LLMOutputError, LLMUnavailable, RunCancelled, new_ref
from app.agents.research.nodes.compile import checked_report
from app.agents.research.nodes.section import outline_item, research_section
from app.agents.research.nodes.writer import numbers_in, write_section
from app.agents.research.prompts import NO_INFO_TEXT, VERIFIER_PROMPT
from app.agents.research.schemas import ClaimCheck, SectionState, VerifyOutput
from app.agents.research.state import cited_ids, text_hash
from app.agents.research.text import (
    join,
    paragraphs,
    sentences,
    source_ids,
    strip_footnotes,
    strip_markers,
    with_markers,
)
from app.llm.health import suggested_wait
from app.tools.passages import bm25_scores, terms
from app.tools.urlcheck import check_urls

logger = logging.getLogger(__name__)

FIX_INSTRUCTIONS = "Focus on facts that the sources state explicitly."
MAX_DROP_SHARE = 0.4
DROPPED = ("no", "off_topic")  # verdicts whose sentence is removed; only "no" is re-cited to another source


def verify_node(state: dict, deps: Deps) -> dict:
    run_id = state["run_id"]
    config = deps.config
    budget = deps.budget(state)
    outline_ids = [item["section_id"] for item in state.get("outline", [])]
    requested = state.get("sections_to_verify")  # None: every section; a list (maybe empty): only those
    to_verify = [s for s in (outline_ids if requested is None else requested) if s in outline_ids]
    sections = {sid: SectionState.model_validate(state["sections"][sid]) for sid in outline_ids
                if sid in state.get("sections", {})}  # fmt: skip
    sources = {sid: dict(s) for sid, s in state.get("sources", {}).items()}
    removed = list(state.get("removed_sources", []))
    warnings: list[str] = []
    events.emit(run_id, events.VERIFY_STARTED, sections=len(to_verify))

    # 1. cited URLs
    cited = {sid for section_id in to_verify if section_id in sections for sid in sections[section_id].cited_source_ids}
    checks = check_urls(
        ((sid, sources[sid]["url"], sources[sid].get("fetched_at")) for sid in sorted(cited) if sid in sources),
        config, client=deps.extra.get("url_client"), resolver=deps.extra.get("resolver"), now=deps.clock.now(),
    )  # fmt: skip
    broken = {sid for sid, status in checks.items() if status == "broken"}
    for sid in broken:
        sources[sid]["status"] = "broken"
        if not any(r["url"] == sources[sid]["url"] for r in removed):
            removed.append({"url": sources[sid]["url"], "reason": "broken_link"})
    if broken:
        for section in sections.values():
            _remove_sources(section, broken)

    # 2-4. claims: the sections are checked at the same time (each its own AI calls), then merged in outline order.
    # Step 2: checking one section after another took 10-14 s per report on Gemini. Each worker runs in a copy of
    # this node's context, so its AI calls are counted in the run's metrics like every other call.
    extra_sources: dict[str, dict] = {}
    counters: dict[str, int] = {}
    working_state = {**state, "sources": sources}
    eligible = [sid for sid in to_verify
                if sid in sections and sections[sid].status not in ("no_info", "failed", "skipped")]  # fmt: skip

    def check(section_id: str) -> tuple[str, Any, BaseException | None]:
        try:
            budget.check()
            # a copy: a stop halfway must leave the section exactly as it was, never half-checked
            return section_id, _verify_section(sections[section_id].model_copy(deep=True), working_state, deps,
                                               budget), None  # fmt: skip
        except BaseException as exc:  # noqa: BLE001 - handled below, in outline order
            return section_id, None, exc

    workers = max(1, min(config.section_concurrency, len(eligible)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="verify") as pool:
        futures = [pool.submit(contextvars.copy_context().run, check, sid) for sid in eligible]
        outcomes = [future.result() for future in futures]

    stopped = False
    for section_id, result, error in outcomes:
        if isinstance(error, RunCancelled):
            raise error
        if isinstance(error, BudgetExceeded):
            warnings.append("verification_incomplete")
            if not stopped:
                events.emit(run_id, events.WARNING, code="verification_incomplete",
                            message="Verification stopped at the time or cost limit")  # fmt: skip
                stopped = True
            continue
        if error is not None:  # fail soft: an unchecked section is better than a failed run
            ref = new_ref()
            logger.error("Verifying section %s of run %s failed [ref %s]", section_id, run_id, ref, exc_info=error)
            section = sections[section_id]
            section.warnings = list(dict.fromkeys([*section.warnings, "verification_incomplete"]))
            warnings.append("verification_incomplete")
            continue
        verified, new_sources, new_counters = result
        sections[section_id] = verified
        extra_sources.update(new_sources)
        for name, value in new_counters.items():  # registry counters only grow: keep the highest
            counters[name] = max(counters.get(name, 0), value)
        if "verification_incomplete" in verified.warnings:
            warnings.append("verification_incomplete")

    # 5. source statuses and the summary
    sources.update(extra_sources)
    supported_by: dict[str, set[str]] = {}
    for section in sections.values():
        for check in section.claim_checks:
            for sid in check.source_ids:
                supported_by.setdefault(sid, set()).add(check.verdict)
    for sid, source in sources.items():
        if source.get("status") == "broken":
            continue
        url_ok = checks.get(sid, "ok") in ("ok", "blocked")
        if url_ok and "yes" in supported_by.get(sid, set()):
            source["status"] = "verified"
        elif sid in supported_by or sid in checks:
            source["status"] = "unverified"
    summary = _summary(sections.values(), config.verify_enabled)
    events.emit(run_id, events.VERIFY_DONE, summary=summary)

    update: dict[str, Any] = {
        "sections": {sid: s.model_dump() for sid, s in sections.items()},
        "sources": sources,
        "removed_sources": removed,
        "verification": summary,
        "warnings": list(dict.fromkeys(warnings)),
        **counters,
    }
    final = {**state, **update, "sources": sources, "sections": update["sections"]}
    update["report"] = checked_report(final, config, now=deps.clock.now().isoformat(timespec="seconds"))
    return update


def _verify_section(
    section: SectionState, state: dict, deps: Deps, budget
) -> tuple[SectionState, dict[str, dict], dict[str, int]]:
    """The section after checking and fixing its claims (and at most max_fix_rounds re-research rounds)."""
    new_sources: dict[str, dict] = {}
    counters: dict[str, int] = {}
    original_raw = section.raw_text
    section = _check_and_fix(section, state, deps, budget)

    failing = _failing(section.claim_checks)
    if failing and section.fix_rounds < deps.config.max_fix_rounds:
        checked = section.model_copy(deep=True)
        try:
            section, new_sources, counters = _fix_round(section, state, deps, budget)
        except RunCancelled:
            raise
        except Exception as exc:  # out of budget, the model down, anything: keep the checked text
            if not isinstance(exc, (BudgetExceeded, LLMUnavailable)):
                logger.exception("Fix round of section %s failed [ref %s]", section.section_id, new_ref())
            section, new_sources, counters = checked, {}, {}
            section.fix_rounds += 1
            section.warnings = list(dict.fromkeys([*section.warnings, "verification_incomplete"]))
        failing = _failing(section.claim_checks)
    if failing:
        section.warnings = list(dict.fromkeys([*section.warnings, "verification_failed"]))
        if not section.raw_text.strip() or not cited_ids(section.raw_text):
            section.status, section.raw_text = "no_info", NO_INFO_TEXT
        else:
            section.status = "weak"
    if section.raw_text != original_raw:
        section.cited_source_ids = cited_ids(section.raw_text)
        section.content_hash = text_hash(section.raw_text)
    return section, new_sources, counters


def _fix_round(section: SectionState, state: dict, deps: Deps, budget) -> tuple[SectionState, dict[str, dict], dict]:
    """Research and write the section once more without its weak sources, then check it again."""
    new_sources: dict[str, dict] = {}
    section.fix_rounds += 1
    sources = state["sources"]
    weak_urls = {sources[sid]["url"] for sid in _weak_sources(section.claim_checks) if sid in sources}
    section.instructions = " ".join(x for x in (section.instructions, FIX_INSTRUCTIONS) if x)
    section.excluded_urls = list(dict.fromkeys([*section.excluded_urls, *sorted(weak_urls)]))
    section.passages = [p for p in section.passages if sources.get(p.source_id, {}).get("url") not in weak_urls]
    rerun_state = {**state, "sections": {**state.get("sections", {}), section.section_id: section.model_dump()}}
    work = research_section(rerun_state, section.section_id, deps, rounds=1)
    new_sources.update(work.sources)
    counters = dict(work.counters)
    section = work.section
    if section.passages:
        section, _ = write_section(rerun_state, section, outline_item(state, section.section_id), deps)
        merged = {**state, "sources": {**sources, **new_sources}}
        section = _check_and_fix(section, merged, deps, budget)
    return section, new_sources, counters


def _check_and_fix(section: SectionState, state: dict, deps: Deps, budget) -> SectionState:
    """Judge every claim, then keep, re-cite or drop it. Rewrites raw_text."""
    passages_by_source: dict[str, list[str]] = {}
    for passage in section.passages:
        passages_by_source.setdefault(passage.source_id, []).append(strip_footnotes(strip_markers(passage.text)))

    structure = [[(s, source_ids(s)) for s in sentences(p)] for p in paragraphs(section.raw_text)]
    claims = [(pi, si, s, ids) for pi, para in enumerate(structure) for si, (s, ids) in enumerate(para) if ids]
    verdicts: dict[int, tuple[str, str]] = {}
    to_ask: list[int] = []
    for n, (_, _, sentence, ids) in enumerate(claims):
        supported = set().union(*(numbers_in(" ".join(passages_by_source.get(i, []))) for i in ids))
        if not numbers_in(strip_markers(sentence)) <= supported:
            verdicts[n] = ("no", "a number is not in the cited passages")
        else:
            to_ask.append(n)

    goal = _goal(state, section.section_id)
    incomplete = False
    if to_ask:
        answers = _ask(
            [(strip_markers(claims[n][2]), claims[n][3]) for n in to_ask], passages_by_source, deps, budget, goal
        )
        if answers is None:
            incomplete = True
            for n in to_ask:
                verdicts[n] = ("unchecked", "the verifier was unavailable")
        else:
            for position, n in enumerate(to_ask, start=1):
                verdicts[n] = answers.get(position, ("unchecked", "no verdict"))

    # Re-cite the "no" claims where another passage of the section supports them (one more LLM call at most).
    recite: dict[int, list[str]] = {}
    for n, (verdict, _) in verdicts.items():
        if verdict == "no":
            alternative = _alternative_source(strip_markers(claims[n][2]), claims[n][3], section)
            if alternative:
                recite[n] = [alternative]
    if recite and not incomplete:
        order = sorted(recite)
        rechecks = [(strip_markers(claims[n][2]), recite[n]) for n in order]
        answers = _ask(rechecks, passages_by_source, deps, budget, goal)
        for position, n in enumerate(order, start=1):
            if answers and answers.get(position, ("no", ""))[0] == "yes":
                claims[n] = (claims[n][0], claims[n][1], with_markers(claims[n][2], recite[n]), recite[n])
                verdicts[n] = ("yes", "re-cited to another source")

    checks: list[ClaimCheck] = []
    kept = [list(para) for para in structure]
    drop_positions: set[tuple[int, int]] = set()
    for n, (pi, si, sentence, ids) in enumerate(claims):
        verdict, reason = verdicts[n]
        checks.append(ClaimCheck(sentence=strip_markers(sentence), source_ids=ids, verdict=verdict, reason=reason))
        if verdict in DROPPED:
            drop_positions.add((pi, si))
        else:
            kept[pi][si] = (sentence, ids)
    new_paragraphs = [
        [s for si, (s, _) in enumerate(para) if (pi, si) not in drop_positions] for pi, para in enumerate(kept)
    ]
    new_paragraphs = [p for p in new_paragraphs if any(source_ids(s) for s in p)]
    section.raw_text = join(new_paragraphs)
    section.claim_checks = checks
    warnings = [w for w in section.warnings if w not in ("weak_support", "verification_incomplete")]
    if any(c.verdict == "partial" for c in checks):
        warnings.append("weak_support")
    if incomplete:
        warnings.append("verification_incomplete")
    section.warnings = list(dict.fromkeys(warnings))
    return section


VERIFY_RETRY_WAIT_S = 8.0


def _goal(state: dict, section_id: str) -> str:
    item = next((i for i in state.get("outline", []) if i.get("section_id") == section_id), {})
    return f"{item.get('title', '')}: {item.get('goal', '')}".strip(": ") or "not given"


def _ask(
    claims: list[tuple[str, list[str]]],
    passages_by_source: dict[str, list[str]],
    deps: Deps,
    budget,
    goal: str = "not given",
) -> dict[int, tuple[str, str]] | None:
    """{claim number: (verdict, reason)} from one verifier call, or None when the verifier is unavailable."""
    lines = [f"{n}. {text} (sources: {', '.join(ids)})" for n, (text, ids) in enumerate(claims, start=1)]
    needed = sorted({i for _, ids in claims for i in ids}, key=lambda s: int(s[1:]))
    passages = "\n".join(f"[{sid}] " + " ".join(passages_by_source.get(sid, [])) for sid in needed)
    prompt = VERIFIER_PROMPT.format(sentences="\n".join(lines), passages=passages, goal=goal)
    for attempt in range(2):
        try:
            result = deps.llm.structured_call("verifier", VerifyOutput, [HumanMessage(prompt)], budget=budget)
            break
        except LLMUnavailable as exc:
            # no AI service answered (the spare was tried too), most often a per-minute limit: wait the seconds the
            # provider asked for (2 to 20; VERIFY_RETRY_WAIT_S when it did not say) and ask once more
            if attempt == 0 and not budget.exhausted():
                wait = suggested_wait(exc, default=VERIFY_RETRY_WAIT_S)
                logger.warning("No AI service could check claims; trying once more in %.0f s", wait)
                deps.clock.sleep(wait)
                if not budget.exhausted():
                    continue
            logger.warning("Verifier call failed; claims stay unchecked")
            return None
        except LLMOutputError:
            logger.warning("Verifier call failed; claims stay unchecked")
            return None
    return {check.i: (check.verdict, check.reason[:120]) for check in result.checks}


def _alternative_source(sentence: str, current: list[str], section: SectionState) -> str | None:
    """Another source of the section whose best passage (BM25 on the sentence) holds all of its numbers."""
    others = [p for p in section.passages if p.source_id not in current]
    if not others:
        return None
    scores = bm25_scores([p.text for p in others], terms(sentence))
    wanted = numbers_in(sentence)
    for index in sorted(range(len(others)), key=lambda i: -scores[i]):
        if scores[index] > 0 and wanted <= numbers_in(others[index].text):
            return others[index].source_id
    return None


def _failing(checks: list[ClaimCheck]) -> bool:
    """More than 40% of the checked claims dropped, or none supported. Unchecked claims (verifier down) do not
    count: a missing verdict is not a failed claim."""
    checked = [c for c in checks if c.verdict != "unchecked"]
    if not checked:
        return False
    dropped = sum(c.verdict in DROPPED for c in checked)
    supported = sum(c.verdict in ("yes", "partial") for c in checked)
    return dropped / len(checked) > MAX_DROP_SHARE or supported < 1


def _weak_sources(checks: list[ClaimCheck]) -> list[str]:
    """Sources that support no claim of the section."""
    good = {sid for c in checks if c.verdict in ("yes", "partial") for sid in c.source_ids}
    return sorted({sid for c in checks for sid in c.source_ids} - good)


def _remove_sources(section: SectionState, broken: set[str]) -> None:
    if not section.raw_text or not set(section.cited_source_ids) & broken:
        return
    new_paragraphs: list[list[str]] = []
    for paragraph in paragraphs(section.raw_text):
        kept: list[str] = []
        for sentence in sentences(paragraph):
            ids = source_ids(sentence)
            if not ids:
                kept.append(sentence)
                continue
            left = [i for i in ids if i not in broken]
            if left:
                kept.append(with_markers(sentence, left))
        if any(source_ids(s) for s in kept):
            new_paragraphs.append(kept)
    section.raw_text = join(new_paragraphs)
    section.passages = [p for p in section.passages if p.source_id not in broken]
    if not section.raw_text:
        section.status, section.raw_text = "no_info", NO_INFO_TEXT
    section.cited_source_ids = cited_ids(section.raw_text)
    section.content_hash = text_hash(section.raw_text)


def _summary(sections, enabled: bool) -> dict[str, Any]:
    checks = [c for s in sections for c in s.claim_checks]
    return {
        "enabled": enabled,
        "claims_total": len(checks),
        "supported": sum(c.verdict == "yes" for c in checks),
        "partial": sum(c.verdict == "partial" for c in checks),
        "dropped": sum(c.verdict == "no" for c in checks),
        "off_topic": sum(c.verdict == "off_topic" for c in checks),  # supported but not about the section: removed
    }
