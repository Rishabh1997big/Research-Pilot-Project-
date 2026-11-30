"""D7 (H5): an analysis as extra sections of a report download (app/export adds them under an "Analysis" heading).

    sections = download_sections(analysis, report_json)   # overall first, then recommendations by kind

Section ids and source ids become what a reader can use: section titles, and [n] markers that match the report's
numbered source list.
"""

from __future__ import annotations

from typing import Any

from app.agents.analysis.recommendations import KINDS
from app.agents.analysis.schema import Analysis
from app.export.common import Section

KIND_TITLES = {"takeaway": "Takeaways", "opportunity": "Opportunities", "risk": "Risks", "next_step": "Next steps"}
LABEL_WORDS = {
    "positive": "Positive",
    "negative": "Negative",
    "neutral": "Neutral",
    "mixed": "Mixed",
    "insufficient": "Not enough information",
}

__all__ = ["download_sections"]


def download_sections(analysis: Analysis, report: dict[str, Any]) -> list[Section]:
    titles = {
        str(s.get("section_id")): str(s.get("title") or s.get("section_id")) for s in report.get("sections") or []
    }
    overall = analysis.overall
    lines = [f"{LABEL_WORDS[overall.label]}. {overall.justification}".strip()]
    judged = [s for s in analysis.sections if s.label != "insufficient"]
    if judged:
        lines.append(
            "By section: " + "; ".join(f"{titles.get(s.section_id, s.section_id)}: {s.label}" for s in judged) + "."
        )
    sections = [Section(number=1, title="Overall sentiment", paragraphs=lines)]
    for kind in KINDS:
        items = [r for r in analysis.recommendations if r.kind == kind]
        if not items:
            continue
        paragraphs = []
        for item in items:
            markers = "".join(f"[{n}]" for n in item.source_ids)
            based_on = ", ".join(titles.get(sid, sid) for sid in item.section_ids)
            paragraphs.append(f"{item.text} {markers}".strip() + f" (from: {based_on})")
        sections.append(Section(number=len(sections) + 1, title=KIND_TITLES[kind], paragraphs=paragraphs))
    return sections
