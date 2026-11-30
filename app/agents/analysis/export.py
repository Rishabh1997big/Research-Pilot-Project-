"""D7 (H5): a saved analysis as extra sections of a report download (PDF, Word, Markdown; see docs/DOWNLOADS.md).

    sections = analysis_sections(analysis, report)   # list[app.export.common.Section], under "Analysis"

Order: the overall sentiment, the sentiment of each section, then the recommendations by kind (takeaways,
opportunities, risks, next steps). Sources are written as the report writes them, "[1, 3]". Empty groups are left out.
"""

from __future__ import annotations

from app.agents.analysis.recommendations import KINDS
from app.agents.analysis.schema import Analysis
from app.chatbot.kb.schema import Report
from app.export.common import Section

KIND_TITLES = {"takeaway": "Takeaways", "opportunity": "Opportunities", "risk": "Risks", "next_step": "Next steps"}

__all__ = ["analysis_sections"]


def analysis_sections(analysis: Analysis, report: Report) -> list[Section]:
    titles = {s.section_id: s.title for s in report.sections}
    overall = analysis.overall
    groups: list[tuple[str, list[str]]] = [
        (
            "Overall sentiment",
            [f"{overall.label.capitalize()}. {overall.justification}{_cite(overall.evidence_source_ids)}"],
        ),
        (
            "Sentiment by section",
            [f"{titles.get(s.section_id, s.section_id)}: {s.label}. {s.justification}" for s in analysis.sections],
        ),
    ]
    for kind in KINDS:
        items = [f"{r.text}{_cite(r.source_ids)}" for r in analysis.recommendations if r.kind == kind]
        groups.append((KIND_TITLES[kind], items))
    kept = [(title, paragraphs) for title, paragraphs in groups if paragraphs]
    return [Section(number=n, title=title, paragraphs=paragraphs) for n, (title, paragraphs) in enumerate(kept, 1)]


def _cite(ids: list[int]) -> str:
    return f" [{', '.join(str(i) for i in ids)}]" if ids else ""
