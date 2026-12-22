"""A generated uncompressed DNG with a known RGGB mosaic, levels, orientation and white balance."""

from __future__ import annotations

import base64
import io
import shutil

import numpy as np
import pytest
from PIL import Image
from pypdf import PdfReader

from converter import registry
from converter.detect import detect
from converter.domain import Problem
from converter.preview import preview
from converter.ui.jobs import default_route

from . import factory

pytestmark = pytest.mark.integration


@pytest.fixture
def camera(tmp_path, multimedia):
    if not multimedia.get("rawpy"):
        pytest.skip("LibRaw unavailable")
    return factory.mosaic_dng(tmp_path / "sensor.jpg", orientation=6)


def rgb16(path, engines):
    raw = factory.ffmpeg(
        engines, "-i", path, "-frames:v", 1, "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1"
    )
    return np.frombuffer(raw, "<u2").reshape(256, 144, 3)


def test_identify_dng_and_orient(camera, multimedia):
    info = detect(camera, multimedia)
    assert (info.kind, info.fmt) == ("camera", "dng")
    assert any(".jpg" in w for w in info.warnings)
    assert (info.details["sensor_width"], info.details["sensor_height"]) == (256, 144)
    assert info.details["dng_version"] == "1.4.0.0" and info.details["white_level"] == 4095
    assert (info.details["width"], info.details["height"]) == (144, 256)
    assert default_route(info, registry.routes(info, multimedia), "").key == "develop:tiff"
    with Image.open(io.BytesIO(base64.b64decode(preview(info, multimedia)))) as im:
        assert im.width == 144 and im.height == 256
        assert im.getpixel((50, 35))[1] < im.getpixel((50, 180))[1]
    with pytest.raises(Problem) as missing:
        detect(camera, {**multimedia, "rawpy": False})
    assert missing.value.code == "dependency"


@pytest.mark.parametrize("ext", ["tiff", "png"])
def test_develop_depth_and_reimport(camera, tmp_path, multimedia, run_job, ext):
    before = factory.sha(camera)
    result = run_job(camera, "develop:" + ext, tone="linear")
    assert result.verification["raw_rendering"] == "linear"
    no_ext = tmp_path / "final"
    shutil.copyfile(result.path, no_ext)
    current = detect(no_ext, multimedia)
    assert current.fmt == ext and current.kind == "image" and current.details["precision"] == 16
    other = "tiff" if ext == "png" else "png"
    keys = registry.routes(current, multimedia)
    assert default_route(current, keys, "").key == "encode-image:" + other
    derived = run_job(current, "encode-image:" + other)
    raw = rgb16(result.path, multimedia)
    assert len(np.unique(raw[:, :, 1])) > 256 and raw.max() > 32768
    assert raw[110, 50, 1] > raw[40, 50, 1]
    np.testing.assert_array_equal(raw, rgb16(derived.path, multimedia))
    assert factory.sha(camera) == before
    ordinary = detect(factory.picture(tmp_path / "low.png"), multimedia)
    joined = registry.common_routes([current, ordinary], multimedia)
    assert "encode-image:" + other not in {r.key for r in joined}


def test_exposure_and_balance(camera, multimedia, run_job):
    fixed = rgb16(run_job(camera, "develop:png", tone="linear").path, multimedia)
    lighter = rgb16(run_job(camera, "develop:png", tone="linear", raw_exposure=1).path, multimedia)
    # Avoid clipped highlights, CFA borders and integer demosaicing noise.
    np.testing.assert_allclose(lighter[20:85, 10:110], 2.0 * fixed[20:85, 10:110], atol=10, rtol=0.001)
    daylight = rgb16(
        run_job(camera, "develop:png", tone="linear", white_balance="daylight").path, multimedia
    )
    assert fixed[:, :, 0].mean() > daylight[:, :, 0].mean() * 1.8
    auto = run_job(camera, "image:jpg", white_balance="auto", highlight="blend", demosaic="ahd", width=90)
    with Image.open(auto.path) as im:
        assert im.size == (90, 160)
    pdf = run_job(camera, "image-pdf:pdf", white_balance="daylight", demosaic="linear")
    assert len(PdfReader(pdf.path).pages) == 1


@pytest.mark.parametrize("ext", ["jxl", "exr"])
def test_develop_to_specialist(camera, multimedia, run_job, ext):
    original = run_job(camera, "develop:png", tone="linear")
    encoded = run_job(camera, "encode-image:" + ext, tone="linear")
    restored = run_job(encoded.path, "decode-image:png")
    np.testing.assert_array_equal(rgb16(original.path, multimedia), rgb16(restored.path, multimedia))


def test_corrupted_dng(camera, multimedia, run_job):
    camera.write_bytes(camera.read_bytes()[:4800])
    with pytest.raises(Problem):
        run_job(camera, "develop:tiff")


def test_preview_output_matches_encoded_camera_file(camera, multimedia, run_job):
    from converter import client

    options = {"white_balance": "daylight", "tone": "fixed", "width": 180}
    paired = client.preview_output(detect(camera, multimedia), "develop:png", options, multimedia)
    final = run_job(camera, "develop:png", **options)
    assert paired["size"] == final.size and paired["width"] == 180
    with (
        Image.open(final.path) as saved,
        Image.open(io.BytesIO(base64.b64decode(paired["output"]))) as previewed,
    ):
        assert previewed.size == saved.size
        assert previewed.tobytes() == saved.convert("RGBA").tobytes()
