"""H1 to H5: download a finished report as PDF, Word (.docx) or Markdown.

    data = export_report(report_json, "pdf")       # bytes
    name = filename_for(report_json, "pdf")         # e.g. japan-hydrogen-strategy-2026-11-29.pdf

Read-only: the report JSON (the frozen contract) is never changed. H5: `analysis` takes extra sections (the analysis
agent's results, once it exists); every format adds them under an "Analysis" heading before the sources.
"""

from __future__ import annotations

from typing import Any

from app.export.common import FORMATS, Document, Section, filename_for, prepare

__all__ = ["FORMATS", "Document", "Section", "export_report", "filename_for", "prepare"]


def export_report(report: dict[str, Any], fmt: str, analysis: list[Section] | None = None) -> bytes:
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt!r}; choose one of {', '.join(FORMATS)}")
    doc = prepare(report, analysis)
    if fmt == "md":
        from app.export.markdown import to_markdown

        return to_markdown(doc)
    if fmt == "docx":
        from app.export.word import to_docx

        return to_docx(doc)
    from app.export.pdf import to_pdf

    return to_pdf(doc)
