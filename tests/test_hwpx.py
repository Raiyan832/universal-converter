"""Generated two-section Hancom OWPML body with reordered spine, styling and a table."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from PIL import Image
from pypdf import PdfReader

from converter.detect import detect
from converter.domain import Problem

XMLNS = "http://www.hancom.co.kr/hwpml/2011/"
PACKAGE = """<opf:package xmlns:opf="http://www.idpf.org/2007/opf">
<opf:manifest>
  <opf:item id="header" href="Contents/header.xml"/>
  <opf:item id="a" href="Contents/section0.xml"/>
  <opf:item id="b" href="section1.xml"/>
  <opf:item id="img" href="BinData/pixel.png"/>
</opf:manifest>
<opf:spine><opf:itemref idref="header"/><opf:itemref idref="b"/><opf:itemref idref="a"/></opf:spine>
</opf:package>"""
SECTION = f'<hs:sec xmlns:hs="{XMLNS}section" xmlns:hp="{XMLNS}paragraph">'
HEAD = f'<hh:head xmlns:hh="{XMLNS}head"><hh:charPr id="7"><hh:bold/></hh:charPr></hh:head>'


def para(value):
    return f"<hp:p><hp:run><hp:t>{value}</hp:t></hp:run></hp:p>"


def cell(text, span=1):
    return (
        f'<hp:tc><hp:subList>{para(text)}</hp:subList><hp:cellSpan rowSpan="1" colSpan="{span}"/></hp:tc>'
    )


BODY = (
    SECTION
    + """
<hp:p><hp:run charPrIDRef="7"><hp:t>한글 Report</hp:t></hp:run>
<hp:run><hp:t> &amp; data<hp:lineBreak/>June<hp:tab/>서울</hp:t></hp:run></hp:p>"""
    + """
<hp:p><hp:run><hp:tbl><hp:tr>"""
    + cell("Results", 2)
    + "</hp:tr><hp:tr>"
    + cell("Name")
    + cell("Count")
    + """
</hp:tr><hp:tr>"""
    + cell("Apple")
    + cell("42")
    + """</hp:tr></hp:tbl>
<hp:t>After table.</hp:t>
<hp:equation><hp:script>x &lt; 3</hp:script></hp:equation>
<hp:ctrl><hp:footNote><hp:subList>"""
    + para("Visible note")
    + """</hp:subList></hp:footNote></hp:ctrl>
<hp:ctrl><hp:header><hp:subList>"""
    + para("Secret header")
    + """</hp:subList></hp:header></hp:ctrl>
</hp:run></hp:p></hs:sec>"""
)


def hwpx(path, package=PACKAGE, body=BODY, manifest=None):
    pixel = io.BytesIO()
    Image.new("RGB", (3, 2), "red").save(pixel, "PNG")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("Contents/content.hpf", package)
        z.writestr("Contents/header.xml", HEAD)
        z.writestr(
            "Contents/section0.xml",
            SECTION + para("Second section. &lt;script&gt;literal&lt;/script&gt;") + "</hs:sec>",
        )
        z.writestr("Contents/section1.xml", body)
        z.writestr("Preview/PrvText.txt", "Obsolete preview")
        z.writestr("Scripts/defaultScripts.js", "Script contents")
        z.writestr("BinData/pixel.png", pixel.getvalue())
        z.writestr("BinData/note.bin", b"Inert")
        if manifest:
            z.writestr("META-INF/manifest.xml", manifest)
    return path


def test_hwpx_spine_and_notes(tmp_path, run_job):
    src = hwpx(tmp_path / "misnamed.docx")
    info = detect(src, {})
    assert info.fmt == "hwpx" and info.kind == "document" and info.details["sections"] == 2
    assert info.details["macros"]
    result = run_job(src, "document:txt")
    text = Path(result.path).read_text("utf-8")
    assert text.startswith("한글 Report & data\nJune\t서울")
    assert "Results\nName\tCount\nApple\t42" in text
    assert "x < 3" in text and "[Visible note]" in text
    assert text.index("After table.") < text.index("Second section.")
    assert all(s not in text for s in ("Secret header", "Obsolete preview", "Script contents"))
    assert any("equations" in msg for msg in result.warnings)
    second = run_job(src, "document:txt", sections="2")
    assert Path(second.path).read_text("utf-8").strip() == "Second section. <script>literal</script>"
    assert (
        Path(run_job(src, "document:txt", sections="2,1").path)
        .read_text("utf-8")
        .startswith("Second section.")
    )
    with pytest.raises(Problem, match="1–2"):
        run_job(src, "document:txt", sections="3")


def test_hwpx_markup_and_print(tmp_path, run_job, qapp):
    src = hwpx(tmp_path / "manuscript")
    html = Path(run_job(src, "document:html").path).read_text("utf-8")
    assert "<strong>한글 Report</strong>" in html and 'colspan="2"' in html
    assert "<script>" not in html and "&lt;script&gt;literal&lt;/script&gt;" in html
    assert html.count("<table") == 1 and "<code>x &lt; 3</code>" in html
    output = run_job(src, "document:pdf")
    pages = PdfReader(output.path).pages
    all_text = "\n".join(p.extract_text() for p in pages)
    assert "Apple" in all_text and "42" in all_text and "Report" in all_text


def test_hwpx_to_editable_word(tmp_path, run_job, engines):
    if not engines["pandoc"]:
        pytest.skip("Rich document writer unavailable")
    src = hwpx(tmp_path / "ordered.hwpx")
    word = run_job(src, "document:docx")
    doc = Document(word.path)
    assert len(doc.tables) == 1
    assert doc.tables[0].cell(0, 1).text.strip() == "Results"
    assert doc.tables[0].cell(2, 1).text.strip() == "42"
    assert any("한글" in run.text and run.bold for p in doc.paragraphs for run in p.runs)
    assert any("Second section." in p.text for p in doc.paragraphs)


def test_hwpx_attachment_inventory_and_media(tmp_path, run_job):
    src = hwpx(tmp_path / "source.hwpx")
    inventory = json.loads(Path(run_job(src, "attachments:json").path).read_text("utf-8"))
    assert [entry["original"] for entry in inventory] == ["BinData/pixel.png", "BinData/note.bin"]
    assert inventory[1]["file"].endswith(".data")
    with zipfile.ZipFile(run_job(src, "attachments:zip").path) as items:
        assert len(items.namelist()) == 2
        with Image.open(io.BytesIO(items.read(inventory[0]["file"]))) as pic:
            assert pic.size == (3, 2) and pic.getpixel((0, 0)) == (255, 0, 0)


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"package": PACKAGE.replace("section1.xml", "../../missing.xml")}, "unsafe"),
        ({"package": PACKAGE.replace("section1.xml", "https://example.invalid/remote.xml")}, "unsafe"),
        ({"package": PACKAGE.replace("section1.xml", "%2e%2e/%2e%2e/section1.xml")}, "unsafe"),
        ({"package": PACKAGE.replace("section1.xml", "section9.xml")}, "corrupt"),
        ({"package": PACKAGE.replace('idref="a"', 'idref="b"')}, "corrupt"),
        ({"package": PACKAGE.replace('idref="b"', 'idref="z"')}, "corrupt"),
        ({"manifest": "<manifest><encryption-data/></manifest>"}, "encrypted"),
        ({"body": "<!DOCTYPE sec>" + BODY}, "unsafe"),
        ({"body": BODY[:-6]}, "corrupt"),
        ({"body": BODY.replace('colSpan="2"', 'colSpan="100000"')}, "limit"),
    ],
)
def test_hwpx_bad_inputs(tmp_path, run_job, kwargs, code):
    src = hwpx(tmp_path / "bad.hwpx", **kwargs)
    with pytest.raises(Problem) as err:
        run_job(src, "document:html")
    assert err.value.code == code
