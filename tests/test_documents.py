from __future__ import annotations

import json
import mailbox
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from docx import Document
from pptx import Presentation
from pypdf import PdfReader

from converter.detect import detect
from converter.domain import Problem
from converter.engines import documents
from converter.registry import routes

from . import factory


@pytest.fixture(scope="module")
def markdown(engines, tmp_path_factory):
    if not engines["pandoc"]:
        pytest.skip("Pandoc unavailable")
    return factory.write(tmp_path_factory.mktemp("markup") / "topic.md", factory.MARKUP)


@pytest.mark.parametrize("fmt", sorted(documents.WRITERS))
def test_available_pandoc_exports(markdown, fmt, run_job, engines):
    info = detect(markdown, engines)
    if "document:" + fmt not in {r.key for r in routes(info, engines)}:
        pytest.skip("Writer unavailable in this Pandoc version")
    out = run_job(info, "document:" + fmt)
    path = Path(out.path)
    if fmt == "docx":
        doc = Document(path)
        assert doc.paragraphs[0].style.name == "Heading 1"
        assert any(r.text == "bold" and r.bold for p in doc.paragraphs for r in p.runs)
        text = " ".join(p.text for p in doc.paragraphs)
        assert "東京" in text and "Café" in text
    elif fmt == "pptx":
        deck = Presentation(path)
        text = " ".join(s.text for slide in deck.slides for s in slide.shapes if s.has_text_frame)
        assert len(deck.slides) == 1  # Pandoc auto uses the first heading with content.
        split = Presentation(run_job(info, "document:pptx", slide_level=2).path)
        assert len(split.slides) == 3 and split.slides[-1].shapes.title.text == "Results"
    elif fmt == "odt":
        with zipfile.ZipFile(path) as z:
            text = z.read("content.xml").decode()
    elif fmt == "epub":
        with zipfile.ZipFile(path) as z:
            assert z.read("mimetype") == b"application/epub+zip"
            text = " ".join(z.read(n).decode() for n in z.namelist() if n.endswith(".xhtml"))
    elif fmt == "ipynb":
        text = str(json.loads(path.read_text("utf-8"))["cells"])
    else:
        text = path.read_text("utf-8-sig")
    assert "Meeting" in text and "item" in text.lower() and "sentence" in text


@pytest.mark.parametrize(
    "fmt", ["docx", "odt", "rtf", "html", "epub", "fb2", "pptx", "ipynb", "org", "rst", "tex"]
)
def test_document_roundtrip(markdown, run_job, fmt):
    doc = run_job(markdown, "document:" + fmt)
    back = run_job(doc.path, "document:txt")
    text = Path(back.path).read_text("utf-8")
    assert "Meeting" in text and "bold" in text and "Item two" in text
    if fmt not in {"rtf"}:
        assert "Café" in text


def test_plain_encoding_and_newline(tmp_path, run_job):
    text = "a\r\nb\ncé\x20Δ\r東京\n" * 40000
    src = factory.write(tmp_path / "sample.log", text, "utf-16")
    before = factory.sha(src)
    out = run_job(src, "document:txt", encoding="utf-8", newline="crlf")
    expected = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    assert Path(out.path).read_bytes() == expected.encode()
    with pytest.raises(Problem) as e:
        run_job(src, "document:txt", encoding="cp1252")
    assert e.value.code == "encoding" and factory.sha(src) == before
    cp = factory.write(tmp_path / "legacy.txt", "Café\nPrix 24 €", "cp1252")
    assert (
        Path(run_job(cp, "document:txt", input_encoding="cp1252").path).read_text("utf-8")
        == "Café\nPrix 24 €"
    )


def test_pdf_text_and_printable_images(markdown, run_job, qapp):
    out = run_job(markdown, "document:pdf", title="Agenda", page_size="Letter")
    pdf = PdfReader(out.path)
    assert abs(float(pdf.pages[0].mediabox.width) - 612) < 0.5
    text = pdf.pages[0].extract_text()
    assert "Agenda" in text and "Meeting" in text and "Café" in text
    rendered = run_job(markdown, "doc-images:zip")
    with zipfile.ZipFile(rendered.path) as z:
        assert z.namelist() and z.read(z.namelist()[0]).startswith(b"\x89PNG")


def test_rtl_document(tmp_path, run_job):
    src = factory.write(tmp_path / "letters.txt", "שלום עולם\n\nمرحبا بالعالم\n\n한국어")
    out = run_job(src, "document:docx", title="Test")
    doc = Document(out.path)
    assert doc.paragraphs[1].text == "שלום עולם"
    assert "w:bidi" in doc.paragraphs[1]._p.xml and "w:bidi" in doc.paragraphs[2]._p.xml
    assert doc.paragraphs[3].text == "한국어"


def test_sanitized_static_html(tmp_path, run_job, markdown):
    markup = """<!doctype html><html><body onload="doNothing()">
        <p>Hello <b>friend</b></p><script>hidden()</script>
        <iframe src="https://example.invalid"></iframe>
        <a href="file:///local">local link</a><img src="https://example.invalid/image.jpg">
        <a href="https://example.com/about">About</a></body></html>"""
    out = run_job(factory.write(tmp_path / "unsafe.html", markup), "document:html")
    converted = Path(out.path).read_text("utf-8")
    assert "Hello" in converted and "friend" in converted and "https://example.com/about" in converted
    assert "default-src 'none'" in converted
    for forbidden in ("example.invalid", "file:///", "hidden()", "<script", "<iframe", "onload", "<img"):
        assert forbidden not in converted


def test_extract_embedded_image(tmp_path, run_job):
    path = factory.rich_document(tmp_path / "meeting.docx")
    result = run_job(path, "attachments:zip")
    with zipfile.ZipFile(result.path) as z:
        assert len(z.namelist()) == 1 and z.read(z.namelist()[0]) == path.with_suffix(".png").read_bytes()


def test_mail_body_and_attachment(tmp_path, run_job):
    msg = EmailMessage()
    msg["Subject"] = "Project Café"
    msg["From"] = "writer@example.invalid"
    msg.set_content("This letter is a fixture.")
    msg.add_attachment(
        b"contents", maintype="application", subtype="octet-stream", filename="../docs/hello.txt"
    )
    path = tmp_path / "sample.eml"
    path.write_bytes(msg.as_bytes())
    out = run_job(path, "document:txt")
    text = Path(out.path).read_text("utf-8")
    assert "Project Café" in text and "letter is a fixture" in text and "contents" not in text
    packed = run_job(path, "attachments:zip")
    with zipfile.ZipFile(packed.path) as z:
        (name,) = z.namelist()
        assert "/" not in name and name.endswith(".data") and z.read(name) == b"contents"
    mbox = tmp_path / "mailbox.mbox"
    box = mailbox.mbox(mbox)
    try:
        box.add(msg)
        msg.replace_header("Subject", "Follow-up")
        box.add(msg)
    finally:
        box.close()
    result = Path(run_job(mbox, "document:txt").path).read_text("utf-8")
    assert "Follow-up" in result and result.count("letter is a fixture") == 2


def test_office_macro_and_external_preflight(tmp_path, engines, run_job):
    src = factory.rich_document(tmp_path / "original.docx")
    macro = tmp_path / "macro.docm"
    linked = tmp_path / "linked.docx"
    import shutil

    shutil.copyfile(src, macro)
    shutil.copyfile(src, linked)
    with zipfile.ZipFile(macro, "a") as z:
        z.writestr("word/vbaProject.bin", b"inert marker")
    info = detect(macro, engines)
    assert info.details["macros"]
    assert not [r for r in routes(info, engines) if r.engine == "office"]
    with zipfile.ZipFile(linked, "a") as z:
        z.writestr(
            "word/_rels/linked.xml.rels",
            '<Relationships><Relationship TargetMode="External" Type="link/image" '
            'Target="https://example.invalid/object.png"/></Relationships>',
        )
    if engines["soffice"]:
        with pytest.raises(Problem) as e:
            run_job(linked, "office:pdf")
        assert e.value.code == "unsafe"


@pytest.mark.parametrize(
    "part,payload",
    [
        (
            "content.xml",
            '<document xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="../other"/></document>',
        ),
        ("content.xml", "<document><script>inert</script></document>"),
        (
            "content.xml",
            '<sheet><cell formula="of:=WEBSERVICE(&quot;https://example.invalid&quot;)"/></sheet>',
        ),
        ("meta.xml", "<!DOCTYPE document><document/>"),
        ("Objects/unused.xml", '<document><field macro-name="inert"/></document>'),
    ],
)
def test_odf_native_preflight(tmp_path, engines, part, payload):
    from converter.engines.officecheck import check_copy

    path = tmp_path / "fixture.odt"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr(part, payload)
    with pytest.raises(Problem) as exc:
        check_copy(path, detect(path, engines))
    assert exc.value.code == "unsafe"


def test_odf_macro_unavailable(tmp_path, engines):
    source = tmp_path / "slides.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        z.writestr("Basic/Standard/inert.xml", "<nothing/>")
    info = detect(source, engines)
    assert info.fmt == "odp" and info.details["macros"]
    assert not any(r.engine.startswith("office") for r in routes(info, engines))
