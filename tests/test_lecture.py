"""Real timed screen, subtitle and spoken tracks across editable and reading outputs."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from docx import Document
from lxml import html
from PIL import Image
from pypdf import PdfReader

from converter.detect import detect
from converter.domain import Problem
from converter.engines import captions
from converter.registry import fields, match

from . import factory

pytestmark = [pytest.mark.integration]


@pytest.fixture(scope="module")
def lecture(multimedia, media_dir):
    if not (multimedia["models"]["whisper"].get("base") and multimedia["models"]["ocr"].get("eng")):
        pytest.skip("Whisper Base and English recognition data required")
    voices = [v["id"] for v in multimedia["voices"] if v["language"].startswith("en")]
    if not voices:
        pytest.skip("Requires an English local voice")
    speech = factory.write(media_dir / "script.txt", factory.SPOKEN)
    audio = factory.convert_fixture(
        speech, "narrate:wav", multimedia, media_dir, {"voice": voices[0]}, isolated=True
    )
    slide = factory.page(media_dir / "slide.png")
    subs = factory.write(
        media_dir / "embedded.srt",
        "1\n00:00:00,000 --> 00:00:03,250\nRed apple\n\n"
        "2\n00:00:04,000 --> 00:00:07,500\nOverlapping lecture notes\n",
    )
    movie = media_dir / "Lecture & 演示.mkv"
    factory.ffmpeg(
        multimedia,
        "-loop",
        1,
        "-framerate",
        5,
        "-i",
        slide,
        "-i",
        audio.path,
        "-i",
        subs,
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:s",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-threads",
        2,
        "-c:a",
        "flac",
        "-c:s",
        "srt",
        "-t",
        12,
        movie,
    )
    return movie


def check_speech(cues):
    words = " ".join(c["text"].casefold() for c in cues)
    assert "train" in words and "library" in words, words


def test_lecture_json_preserves_multitrack_timing(lecture, multimedia, tmp_path, run_job):
    result = factory.convert_fixture(
        lecture,
        "lecture:json",
        multimedia,
        tmp_path / "書",
        {"device": "cpu", "interval": 2.0},
        isolated=True,
    )
    out = Path(result.path)
    data = json.loads(out.read_text("utf-8"))
    assert detect(out, multimedia).kind == "transcript"
    captions.validate_package(data)
    assert data["metadata"]["device"] == "cpu"
    assert data["metadata"]["sample_interval"] == 2
    assert data["metadata"]["time_origin"] == "source"
    assert data["segments"][0]["words"]
    check_speech(data["segments"])
    screen = data["tracks"]["screen"]
    assert len(screen) == 1 and "4729" in screen[0]["text"]
    assert (screen[0]["start"], screen[0]["end"]) == (0, 12)
    subs = data["tracks"]["captions"]
    assert subs[0]["text"] == "Red apple" and subs[1]["start"] == 4.0
    assert not list(tmp_path.rglob("sample-*.png"))
    restored = run_job(out, "captions:json", offset=0.5, scale=2)
    shifted = json.loads(Path(restored.path).read_text("utf-8"))
    assert shifted["metadata"]["model"] == "base"
    assert shifted["tracks"]["screen"][0]["end"] == 24.5
    assert shifted["tracks"]["captions"][1]["start"] == 8.5
    assert run_job(out, "captions:vtt").warnings
    reading = run_job(out, "lecture:docx")
    text = "\n".join(p.text for p in Document(reading.path).paragraphs)
    assert "4729" in text and "Red apple" in text and "library" in text
    pdf = run_job(out, "lecture:pdf")
    text = "\n".join(page.extract_text() for page in PdfReader(pdf.path).pages)
    assert "4729" in text and "library" in text


def test_lecture_illustrated_static_html(lecture, multimedia, tmp_path):
    title = 'Examples <script>alert("hi")</script> & 学習'
    result = factory.convert_fixture(
        lecture,
        "lecture:html",
        multimedia,
        tmp_path,
        {"device": "cpu", "interval": 3.0, "title": title},
        isolated=True,
    )
    doc = html.fromstring(Path(result.path).read_bytes())
    assert doc.xpath("//title")[0].text == title
    assert not doc.xpath("//script|//object|//iframe|//link")
    assert all(url.startswith("#") for url in doc.xpath("//a/@href"))
    assert doc.xpath("//article[@data-track='speech']//a[@href='#screen-0']")
    assert len(doc.xpath("//article[@data-track='captions']")) == 2
    assert "4729" in doc.text_content() and "library" in doc.text_content()
    (src,) = doc.xpath("//img/@src")
    with Image.open(io.BytesIO(base64.b64decode(src.split(",")[1]))) as image:
        assert image.format == "JPEG" and image.width == 640


@pytest.mark.parametrize("absolute", [True, False])
def test_clip_overlapping_captions_without_ocr(lecture, multimedia, tmp_path, absolute):
    result = factory.convert_fixture(
        lecture,
        "lecture:json",
        multimedia,
        tmp_path,
        {"start": 1.0, "duration": 6.0, "device": "cpu", "screen_text": False, "absolute_time": absolute},
        isolated=True,
    )
    doc = json.loads(Path(result.path).read_text("utf-8"))
    assert set(doc["tracks"]) == {"captions"}
    first, second = doc["tracks"]["captions"]
    offset = int(absolute)
    assert (first["start"], first["end"]) == (offset, offset + 2.25)
    assert (second["start"], second["end"]) == (3 + offset, 6 + offset)
    assert doc["segments"][0]["start"] >= offset
    assert doc["segments"][0]["words"][0]["start"] >= offset


def test_lecture_fields_and_disabled_tracks(lecture, multimedia, run_job):
    info = detect(lecture, multimedia)
    route = match(info, "lecture:json", multimedia)
    options = {f.key for f in fields(info, route, multimedia)}
    assert {
        "language",
        "ocr_language",
        "interval",
        "subtitle_stream",
        "audio_stream",
        "video_stream",
    } <= options
    with pytest.raises(Problem, match="Select embedded"):
        run_job(lecture, route.key, screen_text=False, subtitle_stream=-1)
    with pytest.raises(Problem, match="Crop"):
        run_job(lecture, route.key, crop="not a valid region")
    without_ocr = {**multimedia, "tesserocr": False}
    options = {f.key for f in fields(info, route, without_ocr)}
    assert "ocr_language" not in options and "subtitle_stream" in options


@pytest.mark.parametrize(
    "bad",
    [
        {"words": "word"},
        {"words": [{"text": "one", "start": 2, "end": 1}]},
        {"words": [{"text": "one", "start": 0, "end": 0.2, "probability": 9}]},
        {"confidence": float("nan")},
        {"start": False},
        {"no_speech_probability": -1},
    ],
)
def test_reject_malformed_transcript_evidence(bad):
    with pytest.raises(Problem):
        captions.validate([{"text": "one", "start": 0, "end": 1, **bad}])
