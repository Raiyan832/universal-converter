from __future__ import annotations

import io
import zipfile

import pytest
from PIL import Image
from pypdf import PdfReader

from converter.detect import detect
from converter.domain import Problem
from converter.engines import images
from converter.registry import routes

from .factory import picture, write


@pytest.mark.parametrize("extension", sorted(set(images.FORMATS) - {"apng"}))
def test_available_still_outputs(tmp_path, run_job, engines, extension):
    info = detect(picture(tmp_path / "art.png"), engines)
    key = "image:" + extension
    if key not in {r.key for r in routes(info, engines)}:
        pytest.skip("Pillow has no encoder for " + extension)
    out = run_job(info, key)
    with Image.open(out.path) as im:
        im.load()
        assert im.format == images.FORMATS[extension]
        if extension in ("ico", "icns"):
            assert im.width == im.height and im.width >= 128
        else:
            assert im.size == (240, 160)
        assert im.convert("L").getextrema()[1] > im.convert("L").getextrema()[0]


def test_rgba_lossless_flatten_and_fit(tmp_path, run_job):
    source = picture(tmp_path / "transparent.png", alpha=True)
    lossless = run_job(source, "image:webp", lossless=True)
    with Image.open(source) as a, Image.open(lossless.path) as b:
        assert a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()
    flat = run_job(source, "image:jpg", background="#0a6432", quality=98)
    with Image.open(flat.path) as im:
        assert tuple(im.getpixel((0, 0))) == pytest.approx((10, 100, 50), abs=5)
    sized = run_job(source, "image:png", width=120, height=120, rotate=90, grayscale=True)
    with Image.open(sized.path) as im:
        assert im.size == (80, 120) and im.mode == "LA"
    fitted = run_job(source, "image:png", width=110, height=140, fit="fill")
    with Image.open(fitted.path) as im:
        assert im.size == (110, 140)
    with pytest.raises(Problem) as e:
        run_job(source, "image:png", width=50000, height=50000)
    assert e.value.code == "limit"


def test_exif_orientation_and_privacy(tmp_path, run_job):
    path = tmp_path / "oriented.jpg"
    image = Image.new("RGB", (250, 110), color="purple")
    exif = Image.Exif()
    exif[274] = 6
    exif[315] = "Author"
    image.save(path, exif=exif)
    for keep in (False, True):
        out = run_job(path, "image:jpg", metadata=keep)
        with Image.open(out.path) as converted:
            assert converted.size == (110, 250)
            assert converted.getexif().get(274, 1) == 1
            assert converted.getexif().get(315) == ("Author" if keep else None)


@pytest.mark.parametrize("target", ["gif", "apng", "webp", "tiff", "cbz", "pdf"])
def test_sequence_orders_and_roundtrips(tmp_path, run_job, target):
    paths = []
    for i, color in enumerate(("red", "blue", "green")):
        path = tmp_path / f"source-{i}.png"
        Image.new("RGB", (180, 120), color=color).save(path)
        paths.append(path)
    out = run_job(paths, "assemble:" + target)
    if target == "pdf":
        doc = PdfReader(out.path)
        assert len(doc.pages) == 3
        assert doc.pages[0].images[0].image.convert("RGB").getpixel((1, 1)) == (255, 0, 0)
    elif target == "cbz":
        with zipfile.ZipFile(out.path) as z:
            assert len(z.namelist()) == 3
            assert Image.open(io.BytesIO(z.read(z.namelist()[1]))).getpixel((5, 5)) == (0, 0, 255)
        result = run_job(out.path, "comic:pdf", pages="3, 1")
        assert len(PdfReader(result.path).pages) == 2
    else:
        with Image.open(out.path) as im:
            assert im.n_frames == 3
            im.seek(1)
            assert im.convert("RGB").getpixel((5, 5))[2] > 220
        still = run_job(out.path, "image:png", frame=2)
        with Image.open(still.path) as im:
            assert im.convert("RGB").getpixel((5, 5))[2] > 220


def test_svg_local_gradient(tmp_path, run_job):
    src = write(
        tmp_path / "static.svg",
        """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40">
      <defs><linearGradient id="a"><stop offset="0" stop-color="red"/>
      <stop offset="1" stop-color="blue"/></linearGradient></defs>
      <rect width="80" height="40" fill="url( '#a' )"/></svg>""",
    )
    result = run_job(src, "image:png", width=160)
    with Image.open(result.path) as im:
        assert im.size == (160, 80)
        assert im.getpixel((5, 5))[0] > 200 and im.getpixel((148, 5))[2] > 200


@pytest.mark.parametrize(
    "content",
    [
        '<image href="file:///local.png"/>',
        "<script/>",
        "<foreignObject/>",
        '<path onload="x"/>',
        '<rect fill="url(https://example.invalid/test)"/>',
        '<style>@import "test.css"</style>',
        '<use href="other.svg#id"/>',
        "<style>.a{fill:url( ../file.svg )}</style>",
    ],
)
def test_svg_active_content_disabled(tmp_path, run_job, content):
    text = '<svg xmlns="http://www.w3.org/2000/svg" width="50" height="30">' + content + "</svg>"
    with pytest.raises(Problem) as e:
        run_job(write(tmp_path / "bad.svg", text), "image:png")
    assert e.value.code == "unsafe"
