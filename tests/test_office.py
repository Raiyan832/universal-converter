"""Real native layout and legacy Office paths, with independent content checks."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from pypdf import PdfReader

from converter.detect import detect

from . import factory

pytestmark = [pytest.mark.integration, pytest.mark.slow]


@pytest.fixture
def office_job(tmp_path, engines):
    if not engines["soffice"]:
        pytest.skip("LibreOffice unavailable")

    def run(path, target):
        return factory.convert_fixture(
            path, "office:" + target, engines, tmp_path / "converted", isolated=True
        )

    return run


def test_word_layout_and_legacy(tmp_path, office_job, engines):
    docx = factory.rich_document(tmp_path / "quarterly.docx")
    before = factory.sha(docx)
    pdf = office_job(docx, "pdf")
    doc = PdfReader(pdf.path)
    assert len(doc.pages) == 2
    first = doc.pages[0].extract_text()
    assert all(
        word in first for word in ["Apricots", "829", "Quarterly", "Office fixture", "End of report"]
    )
    assert "7831" in doc.pages[1].extract_text()
    assert doc.pages[0].images
    legacy = office_job(docx, "doc")
    assert detect(legacy.path, engines).fmt == "doc"
    restored = office_job(legacy.path, "docx")
    from docx import Document

    read = Document(restored.path)
    assert read.tables[0].cell(1, 1).text == "829" and len(read.inline_shapes) == 1
    assert factory.sha(docx) == before


def test_office_percent_and_unicode_in_staging(tmp_path, engines, monkeypatch):
    import tempfile

    if not engines["soffice"]:
        pytest.skip("LibreOffice unavailable")
    source = factory.rich_document(tmp_path / "文 50%-candidate.docx")
    directory = tmp_path / "測試 & 50%-candidate"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    result = factory.convert_fixture(source, "office:pdf", engines, directory, isolated=True)
    assert Path(result.path).parent == directory
    assert "Apricots" in PdfReader(result.path).pages[0].extract_text()
    assert not list(directory.glob(".uconvert-*"))


def test_slides(tmp_path, office_job):
    pptx = factory.slides(tmp_path / "presentation.pptx")
    odp = office_job(pptx, "odp")
    with zipfile.ZipFile(odp.path) as archive:
        assert "Second slide" in archive.read("content.xml").decode("utf-8")
    pdf = office_job(odp.path, "pdf")
    doc = PdfReader(pdf.path)
    assert len(doc.pages) == 2
    assert "Second slide" in doc.pages[1].extract_text()


def test_spreadsheet_formula(tmp_path, office_job):
    src = factory.spreadsheet(tmp_path / "source.xlsx")
    xls = office_job(src, "xls")
    result = office_job(xls.path, "xlsx")
    from openpyxl import load_workbook

    formula = load_workbook(result.path)
    assert formula.active["D2"].value == "=B2*C2"
    formula.close()
    values = load_workbook(result.path, data_only=True)
    assert values.active["D2"].value == 48
    values.close()


@pytest.mark.parametrize("target", ["docx", "pptx"])
def test_layout_rendered_back_to_pdf(ruled_pdf, run_job, office_job, target):
    import numpy as np
    import pypdfium2 as pdf

    layout = run_job(ruled_pdf, "pdf-layout:" + target, dpi=144, pages="3,1")
    reread = office_job(layout.path, "pdf")

    def frame(doc, i):
        page = doc[i]
        assert page.get_size() == pytest.approx((480, 320), abs=0.12)
        # LibreOffice rounds paper sizes to its own layout units. Compare at
        # the same physical size after supersampling to avoid pixel rounding.
        image = page.render(scale=4).to_pil().convert("L").resize((480, 320))
        return np.asarray(image, dtype=float)

    with pdf.PdfDocument(reread.path) as rendered, pdf.PdfDocument(ruled_pdf) as source:
        assert len(rendered) == 2
        for i, number in enumerate((2, 0)):
            expected = frame(source, number)
            result = frame(rendered, i)
            mae = np.mean(np.abs(expected - result))
            dark = expected < 96
            print(target, number, "MAE", round(mae, 4), "ink", round(np.mean(result[dark]), 4))
            assert mae < 4
            assert np.mean(result[dark]) < 100


def test_office_layout_pages(tmp_path, engines, office_job):
    import io

    from PIL import Image

    source = factory.slides(tmp_path / "deck.pptx")
    out = factory.convert_fixture(
        source,
        "office-pages:zip",
        engines,
        tmp_path / "images",
        {"pages": "2,1", "format": "webp", "dpi": 72},
        isolated=True,
    )
    assert out.verification["pages"] == 2 and out.verification["via"] == "LibreOffice PDF"
    with zipfile.ZipFile(out.path) as z:
        assert z.namelist() == ["page-00002.webp", "page-00001.webp"]
        for name in z.namelist():
            with Image.open(io.BytesIO(z.read(name))) as image:
                assert image.format == "WEBP" and image.size == (720, 540)
                assert image.convert("L").getextrema()[0] < 65


def test_legacy_structure_and_narration(tmp_path, engines, office_job):
    import wave

    from converter.registry import routes

    src = factory.rich_document(tmp_path / "book.docx")
    legacy = Path(office_job(src, "doc").path)
    detected = detect(legacy, engines)
    keys = {r.key for r in routes(detected, engines)}
    assert {"document:epub", "document:md", "narrate:wav"} <= keys
    assert "document:epub" not in {r.key for r in routes(detected, {**engines, "soffice": ""})}
    md = factory.convert_fixture(legacy, "document:md", engines, tmp_path / "md", isolated=True)
    text = Path(md.path).read_text("utf-8")
    assert all(word in text for word in ("Quarterly", "Café", "Apricots", "7831"))
    assert md.verification["via"] == "LibreOffice DOCX"
    if engines["voices"]:
        out = factory.convert_fixture(legacy, "narrate:wav", engines, tmp_path / "wav", isolated=True)
        with wave.open(out.path) as wav:
            assert wav.getnframes() > 3 * wav.getframerate()


def test_odp_to_ebook(tmp_path, engines, office_job):
    from lxml import html

    slides = factory.slides(tmp_path / "class.pptx")
    odp = office_job(slides, "odp")
    result = factory.convert_fixture(
        odp.path, "document:epub", engines, tmp_path / "ebooks", isolated=True
    )
    with zipfile.ZipFile(result.path) as z:
        text = " ".join(
            html.fromstring(z.read(n)).text_content() for n in z.namelist() if n.endswith(".xhtml")
        )
        assert "First slide" in text and "Second slide" in text and "781" in text
    assert result.verification["via"] == "LibreOffice PPTX"


def test_abiword_fixture(tmp_path, office_job, engines):
    src = factory.write(
        tmp_path / "writing.bin",
        """<?xml version="1.0" encoding="UTF-8"?>
<abiword xmlns="http://www.abisource.com/awml.dtd" fileformat="1.0" version="3.0.5" xml:space="preserve">
<section><p><c>Independent AbiWord sample 8507</c></p></section></abiword>""",
    )
    assert detect(src, engines).fmt == "abw"
    out = office_job(src, "pdf")
    assert "8507" in PdfReader(out.path).pages[0].extract_text()


@pytest.mark.parametrize("variant", ["dotx", "ppsx", "xltx"])
def test_template_and_slideshow(tmp_path, engines, office_job, variant):
    factory_fn, ext, target, token = {
        "dotx": (factory.rich_document, "docx", "template", "Quarterly"),
        "ppsx": (factory.slides, "pptx", "slideshow", "First slide"),
        "xltx": (factory.spreadsheet, "xlsx", "template", "Apricots"),
    }[variant]
    src = factory_fn(tmp_path / ("original." + ext))
    wrong = tmp_path / "no-extension"
    with zipfile.ZipFile(src) as original, zipfile.ZipFile(wrong, "w") as out:
        for name in original.namelist():
            data = original.read(name)
            if name == "[Content_Types].xml":
                for kind in [b"document", b"presentation", b"sheet"]:
                    data = data.replace(
                        b"ml." + kind + b".main+xml", b"ml." + target.encode() + b".main+xml"
                    )
            out.writestr(name, data)
    assert detect(wrong, engines).fmt == variant
    assert token in PdfReader(office_job(wrong, "pdf").path).pages[0].extract_text()
