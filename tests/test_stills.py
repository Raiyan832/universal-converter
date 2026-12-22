"""Round-trip specialist image codecs through the production routes."""

from __future__ import annotations

import base64
import io
import shutil
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pypdf import PdfReader

from converter import registry
from converter.detect import detect
from converter.domain import Problem
from converter.engines.stills import CODECS
from converter.preview import preview

from . import factory

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("ext", sorted(CODECS))
def test_specialist_roundtrip(tmp_path, run_job, multimedia, ext):
    path = factory.picture(tmp_path / "source.png")
    info = detect(path, multimedia)
    key = "encode-image:" + ext
    if not any(r.key == key for r in registry.routes(info, multimedia)):
        pytest.skip("Requires a compatible codec and container")
    result = run_job(path, key)
    assert result.verification["format"] == ext.upper()
    no_ext = tmp_path / "輸出"
    shutil.copyfile(result.path, no_ext)
    target = detect(no_ext, multimedia)
    assert (target.kind, target.fmt) == ("codec-image", ext)
    assert (target.details["width"], target.details["height"]) == (240, 160)
    output = run_job(no_ext, "decode-image:png")
    with Image.open(path) as a, Image.open(output.path) as b:
        assert a.size == b.size and b.mode == "RGB"
        diff = np.abs(np.array(a).astype(int) - np.array(b).astype(int))
        assert diff.max() <= (2 if ext == "hdr" else 0)


@pytest.mark.parametrize("ext", ["jls", "jxl", "dpx", "fits", "pfm", "exr"])
def test_grayscale16_survives_roundtrip(tmp_path, multimedia, run_job, ext):
    src = tmp_path / "samples.png"
    samples = np.arange(65536, dtype="<u2").reshape(256, 256)
    Image.fromarray(samples).save(src)
    encoded = run_job(src, "encode-image:" + ext)
    out = run_job(encoded.path, "decode-image:png")
    with Image.open(out.path) as read:
        np.testing.assert_array_equal(np.asarray(read), samples)


@pytest.mark.parametrize("ext", ["jxl", "dpx", "fits", "pfm", "exr"])
def test_color16_preserved(tmp_path, multimedia, run_job, ext):
    raw = np.random.default_rng(345).integers(0, 65536, (36, 64, 3), dtype="<u2")
    source = tmp_path / "rgb.png"
    (tmp_path / "rgb.raw").write_bytes(raw.tobytes())
    factory.ffmpeg(
        multimedia,
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb48le",
        "-s",
        "64x36",
        "-i",
        tmp_path / "rgb.raw",
        "-frames:v",
        1,
        source,
    )
    assert detect(source, multimedia).details["precision"] == 16
    intermediate = run_job(source, "encode-image:" + ext)
    out = run_job(intermediate.path, "decode-image:png")
    assert Path(out.path).read_bytes()[24:26] == b"\x10\x02"
    values = factory.ffmpeg(multimedia, "-i", out.path, "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1")
    assert values == raw.tobytes()


@pytest.mark.parametrize("ext", ["jxl", "dpx", "fits", "exr"])
def test_transparent_and_partial_opacity(tmp_path, multimedia, run_job, ext):
    src = tmp_path / "alpha.png"
    raw = np.random.default_rng(22).integers(1, 256, (32, 64, 4), dtype=np.uint8)
    raw[:, 0, :] = 0
    raw[:, 1, 3] = 255
    Image.fromarray(raw).save(src)
    middle = run_job(src, "encode-image:" + ext)
    out = run_job(middle.path, "decode-image:png")
    if ext == "exr":
        samples = factory.ffmpeg(
            multimedia, "-i", out.path, "-pix_fmt", "rgba64le", "-f", "rawvideo", "pipe:1"
        )
        np.testing.assert_array_equal(
            np.frombuffer(samples, dtype="<u2").reshape(raw.shape), raw.astype("<u2") * 257
        )
    else:
        with Image.open(out.path) as image:
            np.testing.assert_array_equal(np.asarray(image), raw)


def floatmap(path, samples):
    height, width = samples.shape[:2]
    name = "PF" if samples.ndim == 3 else "Pf"
    path.write_bytes(
        f"{name}\n{width} {height}\n-1.0\n".encode("ascii") + samples[::-1].astype("<f4").tobytes()
    )
    return path


@pytest.mark.parametrize("ext", ["jxl", "exr"])
@pytest.mark.parametrize("color", [False, True])
def test_preserve_unbounded_float(tmp_path, run_job, ext, color):
    # Cross a strip boundary and read the final binary floats without a codec.
    shape = (537, 991, 3) if color else (537, 991)
    samples = np.random.default_rng(170).uniform(-0.5, 3.5, shape).astype("<f4")
    src = floatmap(tmp_path / "unlabeled", samples)
    encoded = run_job(src, "encode-image:" + ext)
    assert not encoded.warnings
    output = run_job(encoded.path, "encode-image:pfm")
    header, dimensions, scale, data = Path(output.path).read_bytes().split(b"\n", 3)
    assert header == (b"PF" if color else b"Pf")
    assert dimensions == b"991 537" and float(scale) == -1
    np.testing.assert_array_equal(np.frombuffer(data, "<f4").reshape(shape)[::-1], samples)


def test_exposure_curve_warning_and_preview(tmp_path, multimedia, run_job):
    samples = np.tile([-1, 0, 0.25, 0.5, 1, 2, np.nan, np.inf], (8, 1))
    src = floatmap(tmp_path / "gray.pfm", samples)
    info = detect(src, multimedia)
    assert (info.kind, info.fmt) == ("codec-image", "pfm")
    output = run_job(info, "decode-image:png")
    assert any("clipped" in message for message in output.warnings)
    with Image.open(output.path) as im:
        assert np.asarray(im)[0].tolist() == [0, 0, 16384, 32768, 65535, 65535, 0, 65535]
    shown = preview(info, multimedia)
    with Image.open(io.BytesIO(base64.b64decode(shown))) as im:
        assert np.asarray(im)[0, :, 0].tolist() == [0, 0, 64, 128, 255, 255, 0, 255]
    adjusted = run_job(info, "decode-image:png", exposure=-1, curve="srgb")
    with Image.open(adjusted.path) as im:
        np.testing.assert_allclose(np.asarray(im)[0, :6], [0, 0, 25465, 35199, 48192, 65535], atol=1)
    with pytest.raises(Problem, match="Exposure"):
        run_job(info, "decode-image:png", exposure=-35)


def test_fits_requires_tagged_planes(tmp_path, multimedia, run_job):
    result = run_job(factory.picture(tmp_path / "rgb.png"), "encode-image:fits")
    data = Path(result.path).read_bytes()
    assert data.startswith(b"SIMPLE  =") and b"CTYPE3  =" in data[:2880]
    modified = tmp_path / "unknown.fits"
    modified.write_bytes(data.replace(b"RGB", b"XYZ", 1))
    with pytest.raises(Problem, match="RGB") as err:
        detect(modified, multimedia)
    assert err.value.code == "feature"


def test_controls_and_destinations(tmp_path, multimedia, run_job):
    samples = np.random.default_rng(2).random((24, 36, 3)).astype("<f4")
    src = floatmap(tmp_path / "control.pfm", samples)
    jxl = run_job(src, "encode-image:jxl", width=18, rotate=90, effort=4)
    assert jxl.verification["pixel_format"] == "rgbf32le"
    assert (jxl.verification["width"], jxl.verification["height"]) == (18, 27)
    for fmt in ("webp", "png", "jpg", "tiff"):
        output = run_job(jxl.path, "decode-image:" + fmt, width=120, height=80, rotate=90)
        with Image.open(output.path) as image:
            assert image.size == (120, 80)
    dpx = run_job(src, "encode-image:dpx", depth=10)
    assert dpx.verification["pixel_format"].startswith("gbrp10")
    half = run_job(src, "encode-image:exr", precision="half", compression="rle")
    assert half.verification["pixel_format"] in {"gbrpf16le", "gbrpf32le"}
    restored = run_job(half.path, "encode-image:pfm")
    data = Path(restored.path).read_bytes().split(b"\n", 3)[-1]
    actual = np.frombuffer(data, "<f4").reshape(samples.shape)[::-1]
    np.testing.assert_array_equal(actual, samples.astype("<f2").astype("<f4"))
    with pytest.raises(Problem) as error:
        run_job(floatmap(tmp_path / "wide", np.ones((1, 200))), "encode-image:exr", height=1024)
    assert error.value.code == "limit"


def test_single_frame_in_pattern_like_directory(tmp_path, multimedia, run_job):
    folder = tmp_path / "{day}[look]%03d"
    folder.mkdir()
    source = factory.picture(folder / "part%02d.png")
    assert "image2" not in multimedia["demuxers"]
    encoded = run_job(source, "encode-image:exr")
    moved = folder / "[sample]01.exr"
    shutil.copyfile(encoded.path, moved)
    assert detect(moved, multimedia).fmt == "exr"
    output = run_job(moved, "decode-image:png")
    with Image.open(source) as original, Image.open(output.path) as final:
        np.testing.assert_array_equal(np.asarray(original), np.asarray(final))


def test_integrated_routes(clean_page, tmp_path, multimedia, run_job):
    result = run_job(clean_page, "encode-image:jxl")
    image = detect(result.path, multimedia)
    keys = {r.key for r in registry.routes(image, multimedia)}
    assert "image:png" not in keys and "decode-image:png" in keys
    bmp = run_job(image, "image:bmp", grayscale=True, width=200)
    with Image.open(bmp.path) as im:
        assert im.size == (200, 75)
    text = run_job(image, "ocr:txt")
    assert "4729" in Path(text.path).read_text("utf-8")
    pdf = run_job(image, "image-pdf:pdf")
    assert len(PdfReader(pdf.path).pages) == 1
    joined = run_job([image, clean_page], "assemble:pdf")
    assert len(PdfReader(joined.path).pages) == 2
    clip = run_job(image, "film:mp4", seconds=0.4, width=320)
    assert factory.probe(multimedia, clip.path)["streams"][0]["width"] == 320


def test_16bit_intensities_in_preview_and_opaque_image(tmp_path, run_job, multimedia):
    source = tmp_path / "gradient.png"
    row = np.arange(256, dtype=np.uint16) * 257
    Image.fromarray(np.tile(row, (12, 1))).save(source)
    with Image.open(
        io.BytesIO(base64.b64decode(preview(detect(source, multimedia), multimedia)))
    ) as image:
        np.testing.assert_array_equal(np.asarray(image)[0, :, 1], np.arange(256))
    result = run_job(source, "image:bmp")
    with Image.open(result.path) as image:
        np.testing.assert_array_equal(np.asarray(image.convert("L"))[0], np.arange(256))


def test_preview_frame_selection_and_restrictions(tmp_path, multimedia):
    from converter import client

    path = tmp_path / "sequence.gif"
    pictures = [Image.new("RGB", (120, 64), c) for c in ["red", "blue", "yellow"]]
    pictures[0].save(path, save_all=True, append_images=pictures[1:], duration=100)
    info = detect(path, multimedia)
    compare = client.preview_output(info, "image:png", {"frame": 2, "grayscale": True}, multimedia)
    assert compare["frame"] == 2 and compare["frames"] == 1
    with Image.open(io.BytesIO(base64.b64decode(compare["original"]))) as src:
        assert src.getpixel((3, 3)) == (0, 0, 255, 255)
    with Image.open(io.BytesIO(base64.b64decode(compare["output"]))) as dst:
        r, g, b, a = dst.getpixel((3, 3))
        assert r == g == b and a == 255
    with pytest.raises(Problem) as err:
        client.preview_output(info, "film:mp4", {}, multimedia)
    assert err.value.code == "direction"
    assert list(tmp_path.iterdir()) == [path]
