"""Measure page content, rendering, recognition and video OCR against known originals."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image, ImageChops
from pypdf import PdfReader

from converter.domain import Problem

from . import factory


def normalized(value):
    return " ".join(value.split())


@pytest.fixture
def require_ocr(engines):
    if not engines["tesserocr"] or "eng" not in engines["models"]["ocr"]:
        pytest.skip("Tesseract English pack unavailable")


def test_pdf_selection_split_merge_and_rotation(ruled_pdf, run_job):
    subset = run_job(ruled_pdf, "pdf:pdf", pages="3,1", rotation=90, title="Reordered")
    doc = PdfReader(subset.path)
    assert len(doc.pages) == 2 and doc.metadata.title == "Reordered"
    assert "Chapter 3" in doc.pages[0].extract_text()
    assert doc.pages[0].rotation == doc.pages[1].rotation == 90
    split = run_job(ruled_pdf, "pdf-split:zip", pages="2-3")
    with zipfile.ZipFile(split.path) as archive:
        assert len(archive.namelist()) == 2
        for i, name in enumerate(archive.namelist(), 2):
            single = PdfReader(io.BytesIO(archive.read(name)))
            assert len(single.pages) == 1
            assert f"Chapter {i}" in single.pages[0].extract_text()
    joined = run_job([subset.path, ruled_pdf], "pdf-merge:pdf")
    doc = PdfReader(joined.path)
    assert len(doc.pages) == 5
    for i, number in enumerate([3, 1, 1, 2, 3]):
        assert f"Chapter {number}" in doc.pages[i].extract_text()


@pytest.mark.parametrize("fmt", ["png", "webp", "tiff", "jpg"])
def test_pdf_multi_image(ruled_pdf, run_job, fmt):
    out = run_job(ruled_pdf, "pdf-pages:zip", pages="3,2", dpi=144, format=fmt)
    with zipfile.ZipFile(out.path) as z:
        assert z.namelist() == [f"page-00003.{fmt}", f"page-00002.{fmt}"]
        for key in z.namelist():
            with Image.open(io.BytesIO(z.read(key))) as img:
                assert img.size == (960, 640)
                assert img.convert("L").getextrema() == (0, 255)
    first = run_job(ruled_pdf, "pdf:" + fmt, page=3, dpi=72)
    with Image.open(first.path) as img:
        assert img.size == (480, 320)


@pytest.mark.parametrize("fmt", ["csv", "json", "xlsx"])
def test_ruled_tables(ruled_pdf, run_job, fmt):
    out = run_job(ruled_pdf, "pdf-tables:" + fmt, pages="2")
    if fmt == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(out.path, read_only=True)
        rows = list(wb.active.values)[1:]
        wb.close()
    elif fmt == "json":
        data = json.loads(Path(out.path).read_text("utf-8-sig"))
        rows = [list(item.values()) for item in data]
    else:
        with open(out.path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))[1:]
    assert len(rows) == 3
    assert [str(x) for x in rows[1]] == ["2", "1", "Pencils", "17"]


def test_selectable_layer_to_editable_text(ruled_pdf, run_job):
    from docx import Document

    text = run_job(ruled_pdf, "document:txt", pages="2,1")
    value = Path(text.path).read_text("utf-8")
    assert value.index("Chapter 2") < value.index("Chapter 1")
    assert "Chapter 3" not in value
    converted = run_job(ruled_pdf, "document:docx", pages="3")
    content = "\n".join(p.text for p in Document(converted.path).paragraphs)
    assert "Chapter 3" in content and "Chapter 2" not in content and "Notebooks" in content


@pytest.mark.integration
def test_unicode_ocr_client_and_boxes(clean_page, require_ocr, tmp_path, engines, run_job):
    result = factory.convert_fixture(
        clean_page, "ocr:txt", engines, tmp_path / "東京 — résumé", {"language": "eng"}, isolated=True
    )
    assert normalized(Path(result.path).read_text("utf-8")) == normalized(factory.PRINTED)
    assert result.verification["ocr_mean_confidence"] >= 80
    detail = run_job(clean_page, "ocr:json", language="eng", layout=6, deskew=True)
    obj = json.loads(Path(detail.path).read_text("utf-8"))["pages"][0]
    assert obj["page"] == 1
    assert normalized(obj["text"]) == normalized(factory.PRINTED)
    assert {word["text"] for word in obj["words"]} == set(factory.PRINTED.split())
    assert all(word["width"] > 0 and word["x"] + word["width"] <= obj["width"] for word in obj["words"])


@pytest.mark.integration
def test_searchable_scan_visual_fidelity(clean_page, require_ocr, tmp_path, run_job):
    page2 = factory.page(tmp_path / "second.png", "Second chapter\nThe green ticket\nRoom number 875")
    scan = run_job([clean_page, page2], "assemble:pdf", dpi=150)
    unreadable = PdfReader(scan.path)
    assert not unreadable.pages[0].extract_text().strip()
    with pytest.raises(Problem):
        run_job(scan.path, "document:txt")
    converted = run_job(scan.path, "ocr:pdf", dpi=150, language="eng")
    reopened = PdfReader(converted.path)
    assert len(reopened.pages) == 2
    for i, sample in enumerate(("4729", "875")):
        assert sample in reopened.pages[i].extract_text()
        assert tuple(reopened.pages[i].mediabox) == pytest.approx(
            tuple(unreadable.pages[i].mediabox), abs=0.5
        )
        actual = reopened.pages[i].images[0].image.convert("RGB")
        expected = unreadable.pages[i].images[0].image.convert("RGB")
        assert actual.size == expected.size
        assert ImageChops.difference(actual, expected).getbbox() is None
    edited = run_job(scan.path, "ocr:docx", language="eng", pages="2")
    from docx import Document

    text = " ".join(p.text for p in Document(edited.path).paragraphs)
    assert "875" in text and "4729" not in text


def test_ocr_no_text_is_failure(tmp_path, require_ocr, run_job):
    path = tmp_path / "blank.png"
    Image.new("RGB", (800, 600), "white").save(path)
    with pytest.raises(Problem) as e:
        run_job(path, "ocr:txt", language="eng")
    assert e.value.code == "empty"


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["xlsx", "csv", "md"])
def test_ocr_text_and_cells(clean_page, require_ocr, run_job, fmt):
    out = run_job(clean_page, "ocr:" + fmt, language="eng")
    if fmt == "xlsx":
        from openpyxl import load_workbook

        wb = load_workbook(out.path, read_only=True)
        value = str(list(wb.active.values))
        wb.close()
    else:
        value = Path(out.path).read_text("utf-8-sig")
    assert "4729" in value and "Invoice" in value


@pytest.mark.integration
def test_video_ocr_timeline(tmp_path, clean_page, require_ocr, multimedia, run_job):
    movie = factory.video(multimedia, tmp_path / "titles.mp4", still=clean_page)
    result = run_job(movie, "screen:json", language="eng", interval=0.5)
    doc = json.loads(Path(result.path).read_text("utf-8"))
    assert doc["metadata"]["samples"] == 4
    assert len(doc["segments"]) == 1
    item = doc["segments"][0]
    assert (item["start"], item["end"]) == (0, 2)
    assert "4729" in item["text"] and item["confidence"] > 0.65


def test_word_layout_section_sizes_and_pixels(tmp_path, run_job):
    from docx import Document
    from docx.oxml.ns import qn
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "pages.pdf"
    fixture = Canvas(str(path), invariant=True)
    for size, color in [((600, 300), (0, 1, 0)), ((280, 350), (0, 0, 1))]:
        fixture.setPageSize(size)
        fixture.setFillColorRGB(*color)
        fixture.rect(0, 0, *size, stroke=0, fill=1)
        fixture.showPage()
    fixture.save()
    out = run_job(path, "pdf-layout:docx", pages="2,1", dpi=72, title="Visual copy")
    doc = Document(out.path)
    assert doc.core_properties.title == "Visual copy"
    assert [(s.page_width.pt, s.page_height.pt) for s in doc.sections] == [(280, 350), (600, 300)]
    for anchor, expected in zip(
        doc._element.xpath(".//wp:anchor"), [(0, 0, 255), (0, 255, 0)], strict=True
    ):
        assert anchor.find(qn("wp:positionH")).get("relativeFrom") == "page"
        image_id = anchor.find(".//" + qn("a:blip")).get(qn("r:embed"))
        with Image.open(io.BytesIO(doc.part.related_parts[image_id].blob)) as im:
            assert im.convert("RGB").getpixel((5, 5)) == expected
    assert any("pictures" in w for w in out.warnings)


def test_powerpoint_notes_and_jpeg(ruled_pdf, run_job):
    from pptx import Presentation

    out = run_job(ruled_pdf, "pdf-layout:pptx", pages="3,1", dpi=144, notes=True, format="jpg")
    deck = Presentation(out.path)
    for slide, expected in zip(deck.slides, (3, 1), strict=True):
        assert len(slide.shapes) == 1
        shape = slide.shapes[0]
        assert shape.image.size == (960, 640) and shape.image.ext == "jpg"
        assert f"Chapter {expected}" in slide.notes_slide.notes_text_frame.text
        assert shape.width == deck.slide_width and shape.height == deck.slide_height
    slides = Presentation(run_job(ruled_pdf, "pdf-layout:pptx", pages="1").path).slides
    assert not slides[0].has_notes_slide


@pytest.mark.parametrize("angle", [-10, -3.15, 0, 1.8, 4.5, 8.25])
def test_scan_cleanup_angles(clean_page, angle):
    import numpy as np

    from converter.engines.scan import prepare

    with Image.open(clean_page) as im:
        rotated = im.convert("L").rotate(angle, expand=True, fillcolor=255)
    dirty = factory.noisy_scan(rotated)
    for page, expected in [(rotated, "none"), (dirty, "noise")]:
        source, cleaned, mode, correction = prepare(
            page, dict(cleanup="auto", deskew=True, contrast=True)
        )
        assert correction == pytest.approx(-angle, abs=0.16)
        assert mode == expected and cleaned.size == source.size
        if not angle:
            assert np.array_equal(np.asarray(page), np.asarray(source))


@pytest.mark.parametrize("cleanup", ["auto", "noise", "binary", "shade"])
def test_difficult_ocr_recovery(clean_page, tmp_path, require_ocr, run_job, cleanup):
    import numpy as np

    with Image.open(clean_page) as im:
        rotated = im.convert("L").rotate(4.5, expand=True, fillcolor=255)
    noisy = factory.noisy_scan(rotated)
    if cleanup == "shade":
        shade = np.linspace(0.35, 1, noisy.width)
        noisy = Image.fromarray((np.asarray(noisy) * shade).astype(np.uint8))
    source = tmp_path / "difficult.png"
    noisy.save(source)
    result = run_job(source, "ocr:json", layout=6, language="eng", cleanup=cleanup, deskew=True)
    page = json.loads(Path(result.path).read_text("utf-8"))["pages"][0]
    assert "4729" in page["text"] and "125" in page["text"]
    assert page["confidence"] > 80 and abs(page["rotation_correction"] + 4.5) <= 0.25
    if cleanup in ("auto", "shade"):
        assert normalized(page["text"]) == normalized(factory.PRINTED)


def test_scan_cleanup_keeps_printed_background(clean_page, tmp_path, require_ocr, run_job):
    with Image.open(clean_page) as im:
        original = factory.noisy_scan(im.convert("L")).convert("RGB")
    source = tmp_path / "grainy.png"
    original.save(source)
    pdf = run_job(source, "ocr:pdf", language="eng", layout=6, cleanup="noise", dpi=200)
    page = PdfReader(pdf.path).pages[0]
    assert "4729" in page.extract_text()
    assert not ImageChops.difference(original, page.images[0].image.convert("RGB")).getbbox()
