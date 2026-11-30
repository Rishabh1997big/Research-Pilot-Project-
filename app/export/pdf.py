"""H1: a report as a PDF (fpdf2, A4) in the bundled DejaVu Sans font, so £, °, ², –, ’ and similar print correctly.

A character the font does not have (for example Japanese in a source title) prints as "?" instead of an empty box.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from fontTools.ttLib import TTFont
from fpdf import FPDF
from fpdf.enums import WrapMode, XPos, YPos

from app.export.common import Document, Section, source_note

FONTS = Path(__file__).parent / "fonts"
FAMILY = "DejaVu"
INK = (0x14, 0x18, 0x1F)
SLATE = (0x5B, 0x66, 0x72)
EMBER = (0xB8, 0x3A, 0x17)  # the accent, darkened to read well as small print text
LINE = 5.6  # body line height in mm
NEXT = {"new_x": XPos.LMARGIN, "new_y": YPos.NEXT, "align": "L"}  # left-aligned blocks, each on a new line


@cache
def _covered() -> frozenset[int]:
    return frozenset(TTFont(FONTS / "DejaVuSans.ttf").getBestCmap())


def printable(text: str) -> str:
    covered = _covered()
    return "".join(ch if ord(ch) in covered or ch == "\n" else "?" for ch in text)


class _Pdf(FPDF):
    def footer(self) -> None:
        self.set_y(-14)
        self.set_font(FAMILY, size=8)
        self.set_text_color(*SLATE)
        self.cell(0, 8, f"Made with ResearchPilot · page {self.page_no()}", align="C")


def _heading(pdf: _Pdf, text: str, size: float) -> None:
    if pdf.get_y() > pdf.page_break_trigger - 35:  # keep a heading with the start of its text
        pdf.add_page()
    pdf.ln(4)
    pdf.set_font(FAMILY, "B", size)
    pdf.set_text_color(*INK)
    pdf.multi_cell(0, size * 0.5, printable(text), **NEXT)
    pdf.ln(2)


def _sections(pdf: _Pdf, sections: list[Section], size: float) -> None:
    for section in sections:
        _heading(pdf, f"{section.number}. {section.title}", size)
        pdf.set_font(FAMILY, size=10.5)
        pdf.set_text_color(*(SLATE if section.muted else INK))
        for text in section.paragraphs:
            pdf.multi_cell(0, LINE, printable(text), **NEXT)
            pdf.ln(2.5)


def to_pdf(doc: Document) -> bytes:
    pdf = _Pdf(format="A4")
    pdf.alias_nb_pages("")  # never replace "{nb}" inside report text
    pdf.add_font(FAMILY, "", FONTS / "DejaVuSans.ttf")
    pdf.add_font(FAMILY, "B", FONTS / "DejaVuSans-Bold.ttf")
    pdf.set_title(printable(doc.title))
    pdf.set_author("ResearchPilot")
    pdf.set_subject(printable(doc.topic or doc.title))
    pdf.set_creator("ResearchPilot")
    pdf.set_margins(20, 20, 20)
    pdf.set_auto_page_break(True, margin=20)
    pdf.add_page()

    pdf.set_font(FAMILY, "B", 22)
    pdf.set_text_color(*INK)
    pdf.multi_cell(0, 10, printable(doc.title), **NEXT)
    pdf.ln(2)
    if doc.topic:
        pdf.set_font(FAMILY, size=10.5)
        pdf.multi_cell(0, LINE, printable(f"Topic: {doc.topic}"), **NEXT)
    pdf.set_font(FAMILY, size=9)
    pdf.set_text_color(*SLATE)
    pdf.multi_cell(0, 5, printable(doc.meta), **NEXT)
    pdf.ln(4)

    _sections(pdf, doc.sections, 14)
    if doc.analysis:
        _heading(pdf, "Analysis", 14)
        _sections(pdf, doc.analysis, 12)

    if doc.sources:
        _heading(pdf, "Sources", 14)
        for source in doc.sources:
            pdf.set_font(FAMILY, size=9.5)
            pdf.set_text_color(*INK)
            pdf.multi_cell(0, 5, printable(f"[{source.id}] {source.title}{source_note(source)}"), **NEXT)
            if source.url:
                pdf.set_font(FAMILY, size=8.5)
                pdf.set_text_color(*(EMBER if source.linkable else SLATE))
                link = source.url if source.linkable else None
                pdf.multi_cell(0, 4.5, printable(source.url), link=link, wrapmode=WrapMode.CHAR, **NEXT)
            pdf.ln(1.8)

    return bytes(pdf.output())
