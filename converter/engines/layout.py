"""Page facsimiles for two Office containers. They deliberately contain pixels."""

from __future__ import annotations

import io

from ..domain import Problem
from ..safety import MAX_PART


def picture(image, settings):
    buff = io.BytesIO()
    if settings["format"] == "jpg":
        image.convert("RGB").save(buff, "JPEG", quality=settings["quality"], subsampling=0)
    else:
        image.save(buff, "PNG")
    buff.seek(0)
    return buff


def word_page(doc, page_image, w, h, index, number):
    """Place a picture at paper origin, independent of styles and line-height."""
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    section = doc.add_section() if index else doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if w > h else WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Pt(w), Pt(h)
    section.header_distance = section.footer_distance = Pt(0)
    section.left_margin = section.right_margin = Pt(0)
    section.top_margin = section.bottom_margin = Pt(0)
    p = doc.add_paragraph()
    p.paragraph_format.space_after = p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.line_spacing = Pt(1)
    shape = p.add_run().add_picture(page_image, width=Pt(w), height=Pt(h))
    anchor = shape._inline
    anchor.tag = qn("wp:anchor")
    anchor.attrib.update(
        dict(
            distT="0",
            distB="0",
            distL="0",
            distR="0",
            simplePos="0",
            relativeHeight="0",
            behindDoc="0",
            locked="0",
            layoutInCell="1",
            allowOverlap="1",
        )
    )
    point = OxmlElement("wp:simplePos")
    point.attrib.update(dict(x="0", y="0"))
    anchor.insert(0, point)
    for position, axis in enumerate(("H", "V"), start=1):
        align = OxmlElement("wp:position" + axis)
        align.set("relativeFrom", "page")
        offset = OxmlElement("wp:posOffset")
        offset.text = "0"
        align.append(offset)
        anchor.insert(position, align)
    properties = anchor.find(qn("wp:docPr"))
    properties.set("descr", f"Page {number} from the source PDF")
    properties.addprevious(OxmlElement("wp:wrapNone"))


def slide_page(deck, page_image, w, h, index, number, notes):
    from pptx.util import Pt

    if not index:
        # PowerPoint has a single slide size for the entire presentation.
        unit = min(1.0, 4032 / max(w, h))
        deck.slide_width = Pt(max(72, w * unit))
        deck.slide_height = Pt(max(72, h * unit))
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    width, height = deck.slide_width, deck.slide_height
    scale = min(width / w, height / h)
    x, y = int(w * scale), int(h * scale)
    shape = slide.shapes.add_picture(page_image, (width - x) // 2, (height - y) // 2, x, y)
    shape.name = f"PDF page {number}"
    if notes:
        slide.notes_slide.notes_text_frame.text = notes


def export(c, indices):
    from .pdf import rendered, text_pages

    if c.target == "docx":
        from docx import Document

        doc = Document()
    else:
        from pptx import Presentation

        doc = Presentation()
    doc.core_properties.title = c.settings.get("title", "")[:255]
    notes = text_pages(c.info, indices) if c.settings.get("notes") else None
    size = 0
    rendered_pages = rendered(c.info, indices, c.settings["dpi"], dimensions=True)
    for index, (im, (w, h)) in enumerate(rendered_pages):
        if min(w, h) <= 0:
            raise Problem("Invalid PDF page size.", "invalid")
        number = indices[index] + 1
        image = picture(im, c.settings)
        size += image.getbuffer().nbytes
        if size > MAX_PART:
            raise Problem(
                "The pictures exceed 512 MiB. Use JPEG, lower the resolution or select fewer pages.",
                "limit",
            )
        if c.target == "docx":
            factor = min(1, 1584 / max(w, h))
            if min(w, h) * factor < 36:
                raise Problem(
                    "The page is too narrow for a Word section. Export PNG pages instead.", "feature"
                )
            if factor < 1:
                c.warn("Some pages were scaled to fit Word's 22-inch paper limit.")
            word_page(doc, image, w * factor, h * factor, index, number)
        else:
            text = next(notes) if notes else ""
            if notes and not text.strip():
                c.warn("At least one page had no selectable text for speaker notes.")
            slide_page(doc, image, w, h, index, number, text)
        c.report((index + 1) / len(indices) * 0.93, f"Placing page {number}")
    if notes:
        notes.close()
    doc.save(c.output)
    c.metrics.update(pages=len(indices), image_bytes=size)
    c.warn("Page contents are pictures. Use text extraction or OCR for editable paragraphs.")
