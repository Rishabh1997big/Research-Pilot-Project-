"""H2: a report as a Word file (.docx): real headings, clickable source links, page numbers in the footer."""

from __future__ import annotations

from io import BytesIO

from docx import Document as new_document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph

from app.export.common import Document, Section, source_note

INK = RGBColor(0x14, 0x18, 0x1F)
SLATE = RGBColor(0x5B, 0x66, 0x72)
LINK = "0563C1"


def _hyperlink(paragraph: Paragraph, url: str, text: str) -> None:
    """python-docx has no hyperlink call; this is the standard w:hyperlink element with an external relationship."""
    rel_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rel_id)
    run = OxmlElement("w:r")
    props = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), LINK)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    props.append(color)
    props.append(underline)
    run.append(props)
    body = OxmlElement("w:t")
    body.set(qn("xml:space"), "preserve")
    body.text = text
    run.append(body)
    link.append(run)
    paragraph._p.append(link)


def _page_number(paragraph: Paragraph) -> None:
    for kind, code in (("begin", None), (None, " PAGE "), ("end", None)):
        run = paragraph.add_run()._r
        if kind:
            element = OxmlElement("w:fldChar")
            element.set(qn("w:fldCharType"), kind)
        else:
            element = OxmlElement("w:instrText")
            element.set(qn("xml:space"), "preserve")
            element.text = code
        run.append(element)


def _sections(word, sections: list[Section], level: int) -> None:
    for section in sections:
        word.add_heading(f"{section.number}. {section.title}", level=level)
        for text in section.paragraphs:
            run = word.add_paragraph().add_run(text)
            if section.muted:
                run.italic = True
                run.font.color.rgb = SLATE


def to_docx(doc: Document) -> bytes:
    word = new_document()
    word.core_properties.title = doc.title
    word.core_properties.author = "ResearchPilot"
    word.core_properties.subject = doc.topic or doc.title
    word.styles["Normal"].font.size = Pt(11)
    for name in ("Title", "Heading 1", "Heading 2"):
        word.styles[name].font.color.rgb = INK

    word.add_heading(doc.title, level=0)
    if doc.topic:
        word.add_paragraph(f"Topic: {doc.topic}")
    meta = word.add_paragraph().add_run(doc.meta)
    meta.font.color.rgb = SLATE
    meta.font.size = Pt(9)

    _sections(word, doc.sections, level=1)
    if doc.analysis:
        word.add_heading("Analysis", level=1)
        _sections(word, doc.analysis, level=2)

    if doc.sources:
        word.add_heading("Sources", level=1)
        for source in doc.sources:
            line = word.add_paragraph()
            line.paragraph_format.space_after = Pt(4)
            line.add_run(f"[{source.id}] ")
            if source.linkable:
                _hyperlink(line, source.url, source.title)
            else:
                line.add_run(source.title)
            note = source_note(source)
            if source.linkable and source.url != source.title:
                note += f"\n{source.url}"
            if note:
                tail = line.add_run(note)
                tail.font.color.rgb = SLATE
                tail.font.size = Pt(9)

    footer = word.sections[0].footer.paragraphs[0]
    footer.add_run("Made with ResearchPilot · page ").font.color.rgb = SLATE
    _page_number(footer)

    out = BytesIO()
    word.save(out)
    return out.getvalue()
