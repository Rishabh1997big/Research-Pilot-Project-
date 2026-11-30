"""Write the two edge-case contract samples (contracts/samples/edge_one_source.json, edge_25_sources.json).

    uv run python scripts/make_edge_samples.py

Invented content about the fictional country "Testland" (every source is an example.org page); deterministic, so
running it again changes nothing. Both files follow the frozen report format and are checked, like every sample, by
tests/test_contract_research_to_kb.py and by the chatbot's contract tests.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.research.export import validate_report_json  # noqa: E402
from app.agents.research.state import text_hash  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "contracts" / "samples"
UPDATED = "2026-12-01T10:00:00+00:00"


def source(n: int, label: str) -> dict:
    return {
        "id": n,
        "url": f"https://{label}-{n}.example.org/article",
        "title": f"{label.title()} report {n}",
        "domain": f"{label}-{n}.example.org",
        "accessed_at": "2026-12-01",
        "status": "verified",
    }


def section(index: int, title: str, text: str) -> dict:
    return {
        "section_id": f"s{index}",
        "index": index,
        "title": title,
        "text": text,
        "status": "written",
        "warnings": [],
        "content_hash": text_hash(text),
        "word_count": len(text.split()),
    }


def report(report_id: str, title: str, sections: list[dict], sources: list[dict]) -> dict:
    return {
        "report_id": report_id,
        "title": title,
        "topic": title,
        "version": 1,
        "status": "completed",
        "updated_at": UPDATED,
        "sections": sections,
        "sources": sources,
        "removed_sources": [],
        "verification": {"enabled": True, "claims_total": 0, "supported": 0, "partial": 0, "dropped": 0},
        "warnings": [],
        "metrics": {"latency_s": 0.0, "llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "searches": 0,
                    "fetches": 0, "pages_ok": len(sources)},
    }  # fmt: skip


def one_source() -> dict:
    sections = [
        section(
            1, "Market size", "In Testland, 4200 scooters were sold in 2025 [1]. Sales grew 12 percent on 2024 [1]."
        ),
        section(2, "Charging network", "Testland had 310 public chargers at the end of 2025 [1]."),
        section(3, "Outlook", "The single source expects sales to pass 5000 scooters in 2026 [1]."),
    ]
    return report("edge-one-source", "Scooters in Testland (one source)", sections, [source(1, "scooter-survey")])


def many_sources() -> dict:
    sources = [source(n, "market-study") for n in range(1, 26)]
    sections = []
    for index in range(1, 6):
        first = (index - 1) * 5 + 1
        facts = [f"Study {n} measured {n * 100} units in district {n} [{n}]." for n in range(first, first + 5)]
        sections.append(section(index, f"District group {index}", " ".join(facts)))
    return report("edge-25-sources", "Scooters in Testland (25 sources)", sections, sources)


def main() -> None:
    for name, data in (("edge_one_source", one_source()), ("edge_25_sources", many_sources())):
        problems = validate_report_json(data)
        if problems:
            raise SystemExit(f"{name} breaks the contract: {problems}")
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print("wrote", OUT / f"{name}.json")


if __name__ == "__main__":
    main()
