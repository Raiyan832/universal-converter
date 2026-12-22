"""Bitmap tracks need their own clock and palette, separately from screen OCR."""

from __future__ import annotations

import base64
import csv
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader

from converter import client, registry
from converter.detect import detect
from converter.domain import Problem
from converter.engines import captions, subpictures
from converter.ui.jobs import default_route
from tests import factory
from tests import subpicture_samples as sample


@pytest.fixture
def sup(tmp_path):
    return sample.sup(tmp_path / "test.srt")


def picture_data(path):
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        idx = json.loads(z.read("timing.json"))
        assert len(z.namelist()) == len(idx["pictures"]) + 1
        for entry in idx["pictures"]:
            with Image.open(io.BytesIO(z.read(entry["file"]))) as im:
                assert im.mode == "RGBA" and im.format == "PNG"
                assert im.size == (entry["width"], entry["height"])
                entry["image"] = im.copy()
        return idx["pictures"]


def verify_glyphs(entry, text):
    raw = sample.picture(text)
    art = entry["image"]
    expected = raw.point(lambda x: 255 if x == 2 else 0)
    mask = raw.point(lambda x: 255 if x else 0)
    # DVD decoders may trim transparent margins. Compare in source coordinates.
    full = Image.new("RGBA", raw.size)
    full.paste(art, (entry["x"] - 80, entry["y"] - 250))
    assert full.getchannel("A").tobytes() == mask.tobytes()
    assert full.convert("L").tobytes() == expected.tobytes()


def test_picture_detection_and_optional_ocr(sup, engines):
    info = detect(sup, engines)
    assert (info.kind, info.fmt) == ("bitmap-subtitle", "sup")
    assert info.details["width"] == 720 and info.details["height"] == 480
    routes = registry.routes(info, engines)
    assert all(r.engine == "bitmap" for r in routes)
    assert default_route(info, routes, "").key == "bitmap:srt"
    without = {**engines, "tesserocr": False}
    assert default_route(info, registry.routes(info, without), "").key == "bitmap:zip"
    with pytest.raises(Problem, match="Tesseract"):
        registry.match(info, "bitmap:srt", without)
    with pytest.raises(Problem, match="PyAV"):
        registry.match(info, "bitmap:zip", {**engines, "bitmap_subtitles": []})
    preview = client.preview(info, engines)
    with Image.open(io.BytesIO(base64.b64decode(preview))) as im:
        assert im.size == (524, 102) and len(im.getcolors()) == 3


def test_sup_timing_and_pixels(sup, run_job):
    before = factory.sha(sup)
    result = run_job(sup, "bitmap:zip")
    assert result.verification["pictures"] == 2
    a, b = picture_data(result.path)
    assert (a["start"], a["end"], b["start"], b["end"]) == (1.25, 3.5, 4.0, 6.0)
    verify_glyphs(a, "Morning train")
    verify_glyphs(b, "Library opens")
    assert before == factory.sha(sup)


@pytest.mark.parametrize("source", ["idx", "sub"])
def test_real_dvd_pair_and_ocr(tmp_path, run_job, multimedia, source):
    idx, sub = sample.vobsub(tmp_path, multimedia)
    file = idx if source == "idx" else sub
    info = detect(file, multimedia)
    assert info.kind == "bitmap-subtitle" and info.fmt == "vobsub"
    assert "VobSub pair" in info.summary and "1 track" in info.summary
    (track,) = info.streams("subtitle")
    assert track["tags"]["language"] == "en" and track["cues"] == 2
    output = run_job(info, "bitmap:zip")
    a, b = picture_data(output.path)
    assert (a["start"], b["start"]) == (1.25, 4.0)
    assert (a["end"], b["end"]) == pytest.approx((3.5, 6), abs=0.012)
    verify_glyphs(a, "Morning train")
    verify_glyphs(b, "Library opens")
    result = run_job(info, "bitmap:srt", language="eng")
    decoded = factory.ffmpeg(multimedia, "-i", result.path, "-f", "srt", "pipe:1").decode()
    assert "Morning train" in decoded and "Library opens" in decoded
    assert "00:00:01,250 --> 00:00:03,491" in decoded
    peer = idx if source == "sub" else sub
    with peer.open("ab") as f:
        f.write(b"!")
    with pytest.raises(Problem) as exc:
        run_job(info, "bitmap:zip")
    assert exc.value.code == "changed"


@pytest.mark.parametrize("fmt", ["srt", "vtt", "json", "csv", "txt", "md", "docx", "pdf"])
def test_picture_ocr_targets(sup, run_job, engines, fmt, qapp):
    result = run_job(sup, "bitmap:" + fmt, language="eng")
    assert result.verification["segments"] == 2 and result.verification["unreadable"] == 0
    if fmt in {"srt", "vtt", "json"}:
        cues = captions.read_cues(detect(result.path, engines))
        assert [c["text"] for c in cues] == ["Morning train", "Library opens"]
        assert [(c["start"], c["end"]) for c in cues] == [(1.25, 3.5), (4.0, 6.0)]
        if fmt == "json":
            assert min(c["confidence"] for c in cues) > 0.75
    elif fmt == "csv":
        with Path(result.path).open(encoding="utf-8-sig") as f:
            a, b = csv.DictReader(f)
        assert a["text"] == "Morning train" and float(b["end_s"]) == 6
    else:
        if fmt == "docx":
            from docx import Document

            text = "\n".join(p.text for p in Document(result.path).paragraphs)
        elif fmt == "pdf":
            text = PdfReader(result.path).pages[0].extract_text()
        else:
            text = Path(result.path).read_text("utf-8")
        assert "Morning train" in text and "Library opens" in text


def test_multi_object_and_open_ended(tmp_path, run_job):
    src = tmp_path / "one.sup"
    src.write_bytes(sample.display(12, 0, ("Morning train", "Library opens")))
    out = run_job(src, "bitmap:zip")
    assert any("estimated" in message for message in out.warnings)
    (frame,) = picture_data(out.path)
    assert frame["image"].size == (500, 168) and frame["estimated_stop"]
    assert (frame["start"], frame["end"]) == (12, 15)
    result = run_job(src, "bitmap:json")
    (item,) = json.loads(Path(result.path).read_text(encoding="utf-8"))["segments"]
    assert item["text"].splitlines() == ["Morning train", "Library opens"]


def test_explicit_unreadable_and_ink_colors(tmp_path, run_job):
    a = sample.display(2, 0, "Morning train") + sample.display(4, 1)
    b = sample.display(5, 2, "Library opens") + sample.display(7, 3)
    white = bytes((2, 235, 128, 128, 255))
    black = bytes((2, 16, 128, 128, 255))
    invisible = bytes((1, 16, 128, 128, 0))
    dark = b.replace(white, black).replace(bytes((1, 16, 128, 128, 255)), invisible)
    file = tmp_path / "contrast.sup"
    file.write_bytes(a + dark)
    out = run_job(file, "bitmap:json")
    reader = json.loads(Path(out.path).read_text("utf-8"))["segments"]
    assert out.verification["unreadable"] == 1 and reader[1]["unreadable"]
    assert "[unreadable caption]" in reader[1]["text"] and reader[1]["start"] == 5
    file.write_bytes(dark)
    with pytest.raises(Problem, match="No caption text"):
        run_job(file, "bitmap:srt")
    for ink in ("alpha", "dark"):
        assert "Library opens" in Path(run_job(file, "bitmap:srt", ink=ink).path).read_text("utf-8")


def test_vobsub_index_validation(tmp_path, engines):
    idx = factory.write(tmp_path / "sample.idx", "# VobSub index file, v7\nid: en, index: 0\n")
    with pytest.raises(Problem, match="also needs"):
        detect(idx, engines)
    sub = idx.with_suffix(".sub")
    sub.write_bytes(b"not mpeg")
    with pytest.raises(Problem, match="pack header"):
        detect(idx, engines)
    sub.write_bytes(b"\0\0\1\xba" + bytes(32))
    with pytest.raises(Problem, match="no caption positions"):
        detect(idx, engines)
    for position in ("999999999", "../different", "-1"):
        factory.write(
            idx,
            "# VobSub index file, v7\nid: en, index: 0\ntimestamp: 00:00:01:000, filepos: " + position,
        )
        with pytest.raises(Problem, match="position"):
            detect(idx, engines)


def test_bad_pgs_blocks(sup, run_job):
    good = sup.read_bytes()
    # A partial final clear must not silently acquire a new estimated end.
    sup.write_bytes(good[:-13])
    with pytest.raises(Problem):
        run_job(sup, "bitmap:zip")
    with pytest.raises(Problem, match="dimensions"):
        sup.write_bytes(good[:13] + b"\xff\xff\xff\xff" + good[17:])
        run_job(sup, "bitmap:zip")
    for broken in (b"\x14\0\3\1\2\3", b"\x15\0\4\0\0\0\xc0", b"\x16\0\x10\x01"):
        with pytest.raises(Problem):
            subpictures.Palettes().update(broken)
    with pytest.raises(Problem):
        subpictures.dvd_colors(None, bytes(4), lambda _: None)


def test_select_embedded_track(sup, tmp_path, multimedia, run_job):
    second = tmp_path / "other.sup"
    second.write_bytes(sample.display(3.75, 0, "North station") + sample.display(5, 1))
    mkv = tmp_path / "two.mkv"
    factory.ffmpeg(
        multimedia,
        "-copyts",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=720x480:r=25:d=7",
        "-i",
        sup,
        "-i",
        second,
        "-map",
        "0:v",
        "-map",
        "1:s",
        "-map",
        "2:s",
        "-c:v",
        "libx264",
        "-c:s",
        "copy",
        "-preset",
        "ultrafast",
        "-metadata:s:s:1",
        "language=eng",
        mkv,
    )
    info = detect(mkv, multimedia)
    assert info.kind == "video"
    choices = registry.routes(info, multimedia)
    assert "bitmap:srt" in {r.key for r in choices} and not any(r.engine == "extract" for r in choices)
    out = run_job(info, "bitmap:srt", subtitle_stream=2)
    text = Path(out.path).read_text("utf-8")
    assert "North station" in text and "train" not in text and "00:00:03,750 --> 00:00:05,000" in text
    with pytest.raises(Problem, match="Picture track"):
        run_job(info, "bitmap:zip", subtitle_stream=0)


def test_pgs_m2ts_clock_and_dvd_container(tmp_path, multimedia, run_job, sup):
    path = tmp_path / "video.m2ts"
    factory.ffmpeg(
        multimedia,
        "-copyts",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=720x480:r=25:d=7",
        "-i",
        sup,
        "-map",
        "0:v",
        "-map",
        "1:s",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-c:s",
        "copy",
        "-mpegts_m2ts_mode",
        "1",
        path,
    )
    result = run_job(path, "bitmap:zip")
    a, b = picture_data(result.path)
    assert (a["start"], a["end"], b["start"], b["end"]) == (1.25, 3.5, 4, 6)
    verify_glyphs(b, "Library opens")
    idx, _ = sample.vobsub(tmp_path, multimedia)
    mkv = tmp_path / "captions.mks"
    factory.ffmpeg(multimedia, "-copyts", "-i", idx, "-map", "0:s:0", "-c", "copy", "-f", "matroska", mkv)
    info = detect(mkv, multimedia)
    assert info.kind == "bitmap-subtitle"
    first, second = picture_data(run_job(info, "bitmap:zip").path)
    verify_glyphs(first, "Morning train")
    verify_glyphs(second, "Library opens")
    assert (first["start"], second["start"]) == (1.25, 4.0)


def test_color_and_trailing_data(tmp_path, run_job, sup):
    original = sup.read_bytes()
    color = original.replace(bytes((2, 235, 128, 128, 255)), bytes((2, 81, 240, 90, 127)))
    sup.write_bytes(color)
    frame, _ = picture_data(run_job(sup, "bitmap:zip").path)
    pixel = next(rgb for _, rgb in frame["image"].getcolors() if rgb[-1] == 127)
    assert pixel[0] > 250 and max(pixel[1:3]) < 3
    sup.write_bytes(original + b"PG")
    with pytest.raises(Problem, match="incomplete"):
        run_job(sup, "bitmap:zip")
    sub = tmp_path / "news.sub"
    idx = factory.write(sub.with_suffix(".idx"), "# VobSub index file, v7\n")
    factory.write(sub, "{1}{20}Word\n")
    from converter.ui.jobs import expand_paths

    assert expand_paths([sub, idx], False)[0] == [sub, idx]
