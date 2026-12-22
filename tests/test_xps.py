"""XPS and OpenXPS. The WPF writer also renders independent reference images."""

from __future__ import annotations

import base64
import io
import shutil
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pypdf import PdfReader

from converter import client, registry
from converter.detect import detect
from converter.domain import Problem
from converter.engines import pdf

from .factory import command

NS = "http://schemas.openxps.org/oxps/v1.0"
PAGE = f'<FixedPage xmlns="{NS}" Width="288" Height="192" xml:lang="en-US">'
IMAGE = """<Canvas Clip="M12,12L276,12 276,180 12,180Z">
<Path Data="M0,0 L288,0 288,192 0,192Z">
<Path.Fill><ImageBrush ImageSource="../Images/pixel.png" Viewbox="0,0,12,8" Viewport="0,0,288,192"
 ViewboxUnits="Absolute" ViewportUnits="Absolute"/></Path.Fill></Path>
</Canvas>"""


def openxps(path, body=IMAGE, *, source="Pages/one.fpage", start="/Sequence.fdseq", root=PAGE):
    types = """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
      <Default Extension="fdseq" ContentType="application/vnd.ms-package.xps-fixeddocumentsequence+xml"/>
      <Default Extension="fdoc" ContentType="application/vnd.ms-package.xps-fixeddocument+xml"/>
      <Default Extension="fpage" ContentType="application/vnd.ms-package.xps-fixedpage+xml"/>
      <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
      <Default Extension="png" ContentType="image/png"/></Types>"""
    picture = Image.new("RGB", (12, 8), "blue")
    picture.paste("red", (0, 0, 6, 4))
    buf = io.BytesIO()
    picture.save(buf, "PNG")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Type="{NS}/fixedrepresentation" Id="rA" Target="{start}"/></Relationships>',
        )
        z.writestr(
            "Sequence.fdseq",
            f'<FixedDocumentSequence xmlns="{NS}"><DocumentReference Source="Doc/Document.fdoc"/></FixedDocumentSequence>',
        )
        z.writestr(
            "Doc/Document.fdoc",
            f'<FixedDocument xmlns="{NS}"><PageContent Source="{source}"/></FixedDocument>',
        )
        z.writestr("Doc/Pages/one.fpage", root + body + "</FixedPage>")
        z.writestr("Doc/Images/pixel.png", buf.getvalue())
        z.writestr(
            "Doc/Pages/_rels/one.fpage.rels",
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Type="{NS}/required-resource" Id="rI" Target="../Images/pixel.png"/></Relationships>',
        )
    return path


@pytest.fixture(scope="module")
def wpf(tmp_path_factory):
    shell = shutil.which("pwsh")
    if sys.platform != "win32" or not shell:
        pytest.skip("Windows WPF and PowerShell 7 required for independent XPS generation")
    folder = tmp_path_factory.mktemp("wpf")
    command(
        shell,
        "-NoProfile",
        "-NonInteractive",
        "-STA",
        "-File",
        Path(__file__).with_name("make_xps.ps1").absolute(),
        "-Directory",
        folder,
    )
    return folder / "wpf.xps"


def compare_to_windows(image, base, page):
    actual = np.asarray(image.convert("RGB"), dtype=float)
    with Image.open(base / f"ref-{page}.png") as original:
        reference = np.asarray(original.convert("RGB"), dtype=float)
    assert actual.shape == reference.shape
    delta = np.abs(actual - reference)
    assert delta.mean() < 2.6 and (delta > 25).mean() < 0.03
    # Measure text separately so a blank page or missing glyphs cannot hide in whitespace.
    title = actual[28:108, 24:320]
    assert (title[:, :, 0] < 115).sum() > 850
    assert np.abs(title - reference[28:108, 24:320]).mean() < 9


@pytest.mark.integration
def test_real_xps_print_layout(tmp_path, run_job, engines, wpf):
    info = detect(wpf, engines)
    assert (info.kind, info.fmt, info.details["pages"]) == ("fixed", "xps", 2)
    result = run_job(wpf, "xps:pdf", pages="2,1", title="Orders")
    assert result.verification["pages"] == 2
    assert not result.verification["selectable_text"]
    doc = PdfReader(result.path)
    assert doc.metadata.title == "Orders"
    assert [(p.mediabox.width, p.mediabox.height) for p in doc.pages] == [(288, 432), (432, 288)]
    assert all("/Annots" not in page for page in doc.pages)
    converted = detect(result.path, engines)
    for i, page in enumerate(pdf.rendered(converted, [0, 1], 96)):
        compare_to_windows(page, wpf.parent, 2 - i)
    raw = client.preview(info, engines)
    with Image.open(io.BytesIO(base64.b64decode(raw))) as preview:
        assert preview.width <= 560 and preview.height <= 340 and preview.width > preview.height


@pytest.mark.integration
def test_real_xps_unicode_and_ocr(tmp_path, run_job, engines, wpf):
    plain = Path(run_job(wpf, "document:txt", pages="2").path).read_text("utf-8")
    assert plain.strip() == "Report page 2\nQuarterly units 132\n23.5%\nSecond sheet"
    import docx

    word = docx.Document(run_job(wpf, "document:docx", pages="1").path)
    assert "Report page 1" in word.paragraphs[0].text
    if not engines.get("tesserocr") or "eng" not in engines["models"]["ocr"]:
        pytest.skip("Local English OCR needed")
    recognized = run_job(wpf, "ocr:pdf", language="eng", pages="1", layout=11)
    assert recognized.verification["pages"] == 1 and recognized.verification["selectable_text"]
    extracted = Path(run_job(recognized.path, "document:txt").path).read_text("utf-8")
    assert "Quarterly" in extracted and "132" in extracted


def test_real_xps_image_archive(run_job, wpf):
    out = run_job(wpf, "xps-pages:zip", pages="2,1", format="png", dpi=96)
    with zipfile.ZipFile(out.path) as z:
        assert z.namelist() == ["page-00002.png", "page-00001.png"]
        for n, name in enumerate(z.namelist()):
            with Image.open(io.BytesIO(z.read(name))) as image:
                compare_to_windows(image, wpf.parent, 2 - n)


@pytest.mark.parametrize("fmt", ["png", "jpg", "webp", "tiff"])
def test_openxps_image_brush_clip_and_dpi(tmp_path, run_job, fmt):
    src = openxps(tmp_path / "wrong.docx")
    info = detect(src, {})
    assert (info.kind, info.fmt) == ("fixed", "oxps")
    assert info.details["page_points"] == [216, 144]
    out = run_job(src, "xps:" + fmt, dpi=192)
    with Image.open(out.path) as image:
        assert image.size == (576, 384)
        im = image.convert("RGB")
        assert min(im.getpixel((2, 2))) >= 245
        r, g, b = im.getpixel((72, 72))
        assert r >= 245 and max(g, b) < 12
        assert im.getpixel((440, 280))[2] >= 245
    with pytest.raises(Problem, match="OCR"):
        run_job(src, "document:txt")


def test_openxps_static_paths_and_transform(tmp_path, run_job):
    body = """<Canvas RenderTransform="1,0,0,1,48,30">
       <Path Data="F1 M0,0 L100,0 100,60 0,60Z" Fill="#008800" Stroke="#000000" StrokeThickness="4"/>
       <Path Fill="#80FF0000" Data="M100,0h50v50h-50Z"/>
       <Path Data="M10,110 Q30,90,40,110T70,110" Stroke="#444" StrokeThickness="2"/>
       </Canvas>"""
    src = openxps(tmp_path / "basic.oxps", body=body)
    with Image.open(run_job(src, "xps:png", dpi=96).path) as out:
        assert out.getpixel((10, 10)) == (255, 255, 255)
        assert out.getpixel((65, 50)) == (0, 136, 0)
        assert out.getpixel((48, 50)) == (0, 0, 0)
        assert 120 < out.getpixel((164, 50))[1] < 135


def test_partial_unicode_and_reader_fallback(tmp_path, run_job, engines):
    src = openxps(
        tmp_path / "example",
        body='<Glyphs OriginY="20" UnicodeString="{}{{A}} "/><Glyphs OriginY="20" UnicodeString="1"/><Glyphs OriginY="54" Indices="15,4"/>',
    )
    out = run_job(src, "document:txt")
    assert Path(out.path).read_text("utf-8").strip() == "{{A}} 1"
    assert any("unavailable" in s for s in out.warnings)
    info = detect(src, engines)
    limited = dict(engines, fontTools=False)
    assert registry.match(info, "document:txt", limited)
    with pytest.raises(Problem, match="fontTools"):
        registry.match(info, "xps:pdf", limited)


@pytest.mark.parametrize(
    "params,code",
    [
        ({"start": "https://example.invalid/f.fdseq"}, "unsafe"),
        ({"source": "../../top.fpage"}, "unsafe"),
        ({"source": "Pages/two.fpage"}, "corrupt"),
        ({"root": "<!DOCTYPE FixedPage>" + PAGE}, "unsafe"),
        ({"root": PAGE.replace('Width="288"', 'Width="NaN"')}, "limit"),
        ({"body": IMAGE.replace("../Images/pixel.png", "file:///image.png")}, "unsafe"),
        ({"body": IMAGE.replace("../Images/pixel.png", "///server/f.png")}, "unsafe"),
        ({"body": "<Canvas><Script/></Canvas>"}, "feature"),
        (
            {"body": '<Glyphs FontUri="/missing.ttf" FontRenderingEmSize="12" UnicodeString="Name"/>'},
            "corrupt",
        ),
        (
            {
                "body": '<Glyphs FontUri="https://example.invalid/font" UnicodeString="A" FontRenderingEmSize="12"/>'
            },
            "unsafe",
        ),
        ({"body": '<Path Fill="{StaticResource missing}" Data="M0,0L12,12"/>'}, "corrupt"),
        ({"body": '<Path Fill="#000" Data="M0,0 L1e99,1"/>'}, "limit"),
        ({"body": "<Canvas>" * 66 + "</Canvas>" * 66}, "limit"),
    ],
)
def test_damaged_unsupported_or_unsafe_page(tmp_path, run_job, params, code):
    src = openxps(tmp_path / "sample.oxps", **params)
    with pytest.raises(Problem) as problem:
        run_job(src, "xps:pdf")
    assert problem.value.code == code


def test_expanded_paths_and_clip(tmp_path, run_job):
    body = """<Path Fill="#00AA00">
        <Path.Data><PathGeometry Transform="1,0,0,1,20,12">
        <PathFigure StartPoint="0,0" IsClosed="true">
          <PolyLineSegment Points="150,0 150,80"/>
          <PolyBezierSegment Points="110,80 105,90 80,90"/>
          <PolyQuadraticBezierSegment Points="40,80 0,80"/>
        </PathFigure></PathGeometry></Path.Data></Path>"""
    src = openxps(tmp_path / "expanded.oxps", body=body)
    with Image.open(run_job(src, "xps:png", dpi=96).path) as im:
        assert im.getpixel((40, 35)) == (0, 170, 0)
        assert im.getpixel((10, 25)) == (255, 255, 255)
    invalid = openxps(tmp_path / "incomplete.oxps", body=body.replace("40,80 0,80", "40,80"))
    with pytest.raises(Problem, match="Incomplete"):
        run_job(invalid, "xps:png")


def test_cmap_and_glyph_clusters():
    from converter.engines.xps_draw import _mappings

    data = list(_mappings("(2:1)7,60;(1:2)8,40,5;9,,,-10;,50", "😀ab"))
    assert data == [(7, "", 60, 0, 0), (8, "", 40, 5, 0), (9, "", None, 0, -10), (None, "b", 50, 0, 0)]
    assert list(_mappings("12,80;14,60", "")) == [(12, "", 80, 0, 0), (14, "", 60, 0, 0)]
    with pytest.raises(Problem):
        list(_mappings("(1:2)78", "A"))
