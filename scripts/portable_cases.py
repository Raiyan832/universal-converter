"""Independent inputs and readers for the extended Windows release checks.

This code runs in the development interpreter. Only inputs are shared with
the packaged application. Its worker must not import test dependencies.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from docx import Document
from PIL import Image
from pypdf import PdfReader, PdfWriter

from tests import factory, subpicture_samples, tracker_samples
from tests.test_hwpx import hwpx

CAPTIONS = (
    "1\n00:00:02,000 --> 00:00:04,000\nCafé music\nNotes\n\n"
    "2\n00:00:06,000 --> 00:00:08,000\nSecond line.\n"
)


def inputs(work, tools):
    shell = shutil.which("pwsh.exe")
    if not shell:
        raise RuntimeError("PowerShell 7 with Windows WPF is needed to create the reference XPS.")
    factory.command(
        shell,
        "-NoProfile",
        "-NonInteractive",
        "-STA",
        "-File",
        Path(factory.__file__).with_name("make_xps.ps1").absolute(),
        "-Directory",
        work,
    )
    module = work / "two tracks.mod"
    idx, sub = subpicture_samples.vobsub(work, tools)
    module.write_bytes(tracker_samples.multisong())
    container = work / "embedded.pdf"
    pdf = PdfWriter()
    pdf.add_blank_page(500, 600)
    for name, content in [("../check.exe", b"untrusted"), ("duplicate", b"second"), ("duplicate", b"")]:
        pdf.add_attachment(name, content)
    pdf.write(container)
    return {
        "sensor": factory.mosaic_dng(work / "portrait.jpg", orientation=6),
        "module": module,
        "sup": work / "to-dvd.sup",
        "idx": idx,
        "sub": sub,
        "xps": work / "wpf.xps",
        "captions": factory.write(work / "broadcast.srt", CAPTIONS),
        "hwpx": hwpx(work / "한글.hwpx"),
        "embedded": container,
    }


def check_fixed_pages(work, path):
    reader = PdfReader(path)
    assert [(p.mediabox.width, p.mediabox.height) for p in reader.pages] == [(288, 432), (432, 288)]
    errors = []
    with pdfium.PdfDocument(path) as pdf:
        for i, number in enumerate((2, 1)):
            page = pdf[i]
            bitmap = page.render(scale=96 / 72)
            try:
                actual = np.asarray(bitmap.to_pil().convert("RGB"), dtype=np.int16)
                with Image.open(work / f"ref-{number}.png") as expected:
                    reference = np.asarray(expected.convert("RGB"), dtype=np.int16)
                assert actual.shape == reference.shape
                difference = np.abs(actual - reference)
                assert difference.mean() < 2.6 and (difference > 25).mean() < 0.03
                assert difference[28:108, 24:320].mean() < 9
                errors.append(round(float(difference.mean()), 4))
            finally:
                bitmap.close()
                page.close()
    return errors


def check(work, files, tools):
    def pixels(key):
        raw = factory.ffmpeg(
            tools, "-i", files[key], "-frames:v", 1, "-pix_fmt", "rgb48le", "-f", "rawvideo", "pipe:1"
        )
        return np.frombuffer(raw, "<u2").reshape(256, 144, 3)

    developed = pixels("sensor_png")
    assert developed[110, 50, 1] > developed[40, 50, 1] and np.unique(developed).size > 256
    np.testing.assert_array_equal(developed, pixels("recovered"))
    sound = factory.ffmpeg(tools, "-i", files["tracker"], "-ar", 44100, "-ac", 1, "-f", "s16le", "pipe:1")
    audio = np.frombuffer(sound, "<i2")
    assert abs(len(audio) / 44100 - 7.78) < 0.15
    tone = int(np.argmax(np.abs(np.fft.rfft(audio[:44100].astype(float)))))
    assert abs(tone - 523) < 2
    stl = files["stl"].read_bytes()
    assert len(stl) == 1280 and stl[3:11] == b"STL25.01"
    assert stl[1029:1037] == bytes([0, 0, 2, 0, 0, 0, 4, 0]) and b"Caf\xc2e music\x8aNotes" in stl
    decoded = factory.ffmpeg(tools, "-i", files["scc"], "-f", "srt", "pipe:1").decode("utf-8")
    # The FFmpeg decoder adds font and position tags for pop-on captions.
    plain = decoded.replace('<font face="Monospace">', "").replace("</font>", "").replace(r"{\an7}", "")
    assert plain.strip() == CAPTIONS.strip(), decoded
    doc = Document(files["hwpx_doc"])
    assert len(doc.tables) == 1 and doc.tables[0].cell(2, 1).text.strip() == "42"
    assert any("한글" in run.text and run.bold for p in doc.paragraphs for run in p.runs)
    assert any("Second section." in p.text for p in doc.paragraphs)
    assert files["sylk"].read_bytes().startswith(b"ID;")
    assert b"VECTORS\r\n0,3" in files["dif"].read_bytes()
    rows = json.loads(files["reimported"].read_text("utf-8"))
    assert rows == [
        {"name": "Smith, Mary", "city": "Montréal", "count": "12"},
        {"name": "Lee", "city": "東京", "count": "9"},
    ], rows
    with zipfile.ZipFile(files["attached"]) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names)) == 3 and archive.testzip() is None
        assert all(name.endswith(".data") and not set(name).intersection("/\\:") for name in names)
        assert sorted(archive.read(n) for n in names) == [b"", b"second", b"untrusted"]
    with zipfile.ZipFile(files["pictures"]) as archive:
        a, b = json.loads(archive.read("timing.json"))["pictures"]
        assert (a["start"], a["end"], b["start"], b["end"]) == (1.25, 3.5, 4, 6)
        for record, line in ((a, "Morning train"), (b, "Library opens")):
            with archive.open(record["file"]) as stream, Image.open(stream) as frame:
                reference = subpicture_samples.picture(line)
                assert frame.mode == "RGBA" and frame.size == reference.size
                assert (
                    frame.convert("L").tobytes()
                    == reference.point(lambda x: 255 if x == 2 else 0).tobytes()
                )
                assert (
                    frame.getchannel("A").tobytes()
                    == reference.point(lambda x: 255 if x else 0).tobytes()
                )
    words = json.loads(files["picture_words"].read_text("utf-8"))["segments"]
    assert [w["text"] for w in words] == ["Morning train", "Library opens"]
    assert [w["start"] for w in words] == [1.25, 4]
    assert [w["end"] for w in words] == [3.491, 5.991]
    return {
        "xps_page_rgb_mean_abs_error_255": check_fixed_pages(work, files["print"]),
        "tracker_subsong_2_peak_hz": tone,
        "verified_rgb16_samples": developed.size,
        "scc_cues_read_by_ffmpeg": 2,
    }
