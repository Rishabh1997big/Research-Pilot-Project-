"""Produce ONE sample report export for the chatbot hand-off and check it against the frozen contract.

    uv run python scripts/export_sample_report.py                       # real LLM, search and web (capped)
    uv run python scripts/export_sample_report.py --fakes               # the test fakes and fixture pages

The report comes from the agent's normal path: run_research_sync (RA17) with the outline auto-approved, whose final
report is built by the compiler's to_report_json / checked_report (RA11). Nothing in the agent is changed here.
Every source URL must be a page this run actually fetched (the page cache is off, and the fetcher records every page
it read). The export is saved to contracts/samples/sample_report.json and checked twice: with the project's
validate_report_json, and with an independent check written from the frozen contract.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT = ROOT / "contracts" / "samples" / "sample_report.json"
TOPIC = "State of electric two-wheelers in India"
FIXED_TEXTS = {
    "No reliable information found for this section.",
    "This section could not be written. Please try a change request for this section.",
    "This section was not researched because the time or cost limit was reached.",
}
CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
S_MARKER = re.compile(r"\[S\d+")
SECTION_ID = re.compile(r"^s\d+$")
REPORT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def contract_violations(report: dict, read_urls: set[str] | None) -> list[str]:
    """The frozen contract, checked independently of the project's own validator."""
    problems: list[str] = []
    report_id = report.get("report_id")
    if not isinstance(report_id, str) or not REPORT_ID.match(report_id):
        problems.append(f"report_id {report_id!r} does not match ^[A-Za-z0-9_-]{{1,64}}$")
    elif not re.fullmatch(r"[0-9a-f]{12}", report_id):
        problems.append(f"report_id {report_id!r} is not a 12-hex-character run id")
    if not isinstance(report.get("title"), str) or not report["title"].strip():
        problems.append("title is missing or empty")
    if not isinstance(report.get("topic", None), str):
        problems.append("topic is missing or not a string")
    try:
        datetime.fromisoformat(str(report.get("updated_at")))
    except ValueError:
        problems.append(f"updated_at {report.get('updated_at')!r} is not an ISO time")

    sections = report.get("sections")
    sources = report.get("sources")
    if not isinstance(sections, list) or not sections:
        problems.append("sections must be a list with at least 1 section")
        sections = []
    if not isinstance(sources, list):
        problems.append("sources must be a list")
        sources = []

    ids = [s.get("id") for s in sources]
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        problems.append("a source id is not an int")
    if sorted(i for i in ids if isinstance(i, int)) != list(range(1, len(ids) + 1)) or len(set(ids)) != len(ids):
        problems.append(f"source ids are not unique 1..N: {ids}")
    broken = set()
    for source in sources:
        sid = source.get("id")
        if not str(source.get("url", "")).startswith(("http://", "https://")):
            problems.append(f"source {sid}: url does not start with http:// or https://")
        if not isinstance(source.get("title"), str):
            problems.append(f"source {sid}: title is not a string")
        if source.get("status") not in ("verified", "unverified", "broken"):
            problems.append(f"source {sid}: status {source.get('status')!r} is not allowed")
        if source.get("status") == "broken":
            broken.add(sid)
        if read_urls is not None and source.get("url") not in read_urls:
            problems.append(f"source {sid}: {source.get('url')} was not fetched in this run")

    section_ids = [s.get("section_id") for s in sections]
    indexes = [s.get("index") for s in sections]
    if len(set(section_ids)) != len(section_ids):
        problems.append(f"section ids are not unique: {section_ids}")
    if sorted(i for i in indexes if isinstance(i, int)) != list(range(1, len(indexes) + 1)):
        problems.append(f"section indexes are not unique 1-based ints: {indexes}")
    cited: set[int] = set()
    for section in sections:
        sid = section.get("section_id")
        if not isinstance(sid, str) or not SECTION_ID.match(sid):
            problems.append(f"section id {sid!r} does not look like s1, s2, ...")
        if not isinstance(section.get("title"), str) or not section["title"].strip():
            problems.append(f"section {sid}: title is empty")
        text = section.get("text")
        if not isinstance(text, str) or not text.strip():
            problems.append(f"section {sid}: text is empty")
            continue
        if S_MARKER.search(text):
            problems.append(f"section {sid}: has [S#] markers")
        numbers = {int(n) for group in CITATION.findall(text) for n in re.split(r"\s*,\s*", group)}
        if text in FIXED_TEXTS and numbers:
            problems.append(f"section {sid}: a fixed empty-section text carries citations")
        if section.get("status") in ("no_info", "failed", "skipped") and text not in FIXED_TEXTS:
            problems.append(f"section {sid}: empty section ({section.get('status')}) without its fixed text")
        for n in sorted(numbers):
            if n not in ids:
                problems.append(f"section {sid}: cites [{n}], which is not a source")
            if n in broken:
                problems.append(f"section {sid}: cites broken source [{n}]")
        cited |= numbers
    for sid in ids:
        if sid not in cited:
            problems.append(f"source {sid} is never cited")
    for removed in report.get("removed_sources", []):
        if not {"url", "reason"} <= set(removed):
            problems.append(f"removed_sources entry {removed} needs url and reason")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fakes", action="store_true", help="use the test fakes instead of real services")
    parser.add_argument("--max-llm-calls", type=int, default=40)
    parser.add_argument("--max-fetches", type=int, default=25)
    args = parser.parse_args(argv)

    from app.agents.research.config import ResearchConfig
    from app.agents.research.evaluate import run_research_sync
    from app.agents.research.export import validate_report_json
    from app.agents.research.schemas import PageResult
    from app.tools.reader import HttpFetcher
    from app.tools.search import canonical_url

    config = ResearchConfig.from_env().with_overrides(
        max_llm_calls=args.max_llm_calls, max_total_fetches=args.max_fetches, cache_mode="off", version_tag="sample"
    )
    read_urls: set[str] = set()
    if args.fakes:
        from tests.research.world import World

        world = World(titles=("Market size", "Key players", "Charging network"))
        kwargs = {"llm_factory": lambda role: world.llm, "search": world.search, "fetcher": world.fetcher}
        result = run_research_sync(TOPIC, config=config, **kwargs)
        read_urls = {canonical_url(u) for u in world.fetcher.fetched if world.fetcher.pages.get(u)
                     and world.fetcher.pages[u].status == "ok"}  # fmt: skip
    else:

        class RecordingFetcher(HttpFetcher):
            def fetch(self, url: str) -> PageResult:
                page = super().fetch(url)
                if page.status == "ok":
                    read_urls.add(page.final_url)
                return page

        result = run_research_sync(TOPIC, config=config, fetcher=RecordingFetcher(config))

    report = result.report_json
    if report is None:
        print(f"No report: the run ended with status {result.status}")
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    citations = sum(len(re.findall(r"\[\d+\]", s["text"])) for s in report["sections"])
    print(f"Run {result.run_id}: {result.status} ({'fakes' if args.fakes else 'real services'})")
    print(f"Saved: {OUT.relative_to(ROOT)}")
    print(f"Sections: {len(report['sections'])}  Sources: {len(report['sources'])}  Citation markers: {citations}")
    print(f"LLM calls: {int(result.state_metrics.get('llm_calls', 0))}  Fetches: "
          f"{int(result.state_metrics.get('fetches', 0))}")  # fmt: skip
    for section in report["sections"]:
        print(f"  {section['index']}. {section['section_id']} {section['title']} [{section['status']}]")
    print("Top-level keys:", list(report))
    print("validate_report_json:", validate_report_json(report))
    violations = contract_violations(report, read_urls)
    print("Contract check:", violations or "none")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
