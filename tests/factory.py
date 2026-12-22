"""Small, deterministic inputs and independent readers used by conversion tests."""

from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import subprocess
import wave
from contextlib import chdir
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from converter import client
from converter.detect import detect
from converter.domain import Info, Request, Result, quiet
from converter.worker import convert

PRINTED = "Local conversion test\nInvoice number 4729\nThe total is 125 dollars."
SPOKEN = (
    "The morning train leaves at nine o'clock. Please bring your blue notebook. "
    "We will meet at the library after lunch."
)
SUB = "1\n00:00:00,100 --> 00:00:00,700\nRed apple\n\n2\n00:00:00,850 --> 00:00:01,700\nBlue ocean\n"
MARKUP = (
    "# Meeting notes\n\nFirst **bold** sentence. Café. 東京\n\n## Results\n\n- Item one\n- Item two\n"
)
CSV = 'name,city,count\n"Smith, Mary",Montréal,12\nLee,東京,9\n'


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write(path, text, encoding="utf-8"):
    path = Path(path)
    path.write_text(text, encoding=encoding, newline="")
    return path


def font(size=55):
    for name in (
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts/arial.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if name.is_file():
            return ImageFont.truetype(str(name), size)
    return ImageFont.load_default(size)


def page(path, text=PRINTED):
    im = Image.new("RGB", (1200, 450), "white")
    ImageDraw.Draw(im).multiline_text((70, 62), text, fill="#12202b", font=font(), spacing=31)
    im.save(path, "PNG")
    return path


def noisy_scan(gray):
    import numpy as np

    noise = np.random.default_rng(302).normal(0, 28, (gray.height, gray.width))
    return Image.fromarray(np.clip(np.array(gray) * 0.67 + 49 + noise, 0, 255).astype("uint8"))


def picture(path, size=(240, 160), alpha=False):
    mode = "RGBA" if alpha else "RGB"
    im = Image.new(mode, size, (0, 0, 0, 0) if alpha else (10, 20, 60))
    dr = ImageDraw.Draw(im)
    dr.rectangle((10, 10, size[0] // 2, size[1] // 2), fill="#de482b")
    dr.ellipse((size[0] // 2, 10, size[0] - 10, size[1] - 10), fill="#29cfa9")
    im.save(path, "PNG")
    return path


def pdf(path):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(480, 320), invariant=True)
    for i in range(1, 4):
        c.setFont("Helvetica-Bold", 19)
        c.drawString(36, 255, f"Chapter {i}")
        c.setFont("Helvetica", 13)
        c.drawString(36, 220, f"Verified sample number {i}.")
        c.grid([36, 180, 300], [180, 145, 110, 75])
        for j, row in enumerate([("Material", "Quantity"), ("Pencils", "17"), ("Notebooks", "8")]):
            for x, value in zip([46, 190], row, strict=True):
                c.drawString(x, 157 - j * 35, value)
        c.showPage()
    c.save()
    return path


def tone(path, seconds=2, rate=44100, hz=440, channels=1):
    with wave.open(str(path), "wb") as f:
        f.setparams((channels, 2, rate, 0, "NONE", ""))
        frames = bytearray()
        for i in range(round(rate * seconds)):
            for k in range(channels):
                val = int(18000 * math.sin(2 * math.pi * (hz + k * 330) * i / rate))
                frames += struct.pack("<h", val)
        f.writeframes(frames)
    return path


def command(*args, timeout=90):
    p = subprocess.run(
        list(map(str, args)),
        capture_output=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[-1600:])
    return p.stdout


def ffmpeg(tools, *args):
    return command(tools["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error", *args)


def probe(tools, path):
    return json.loads(
        command(tools["ffprobe"], "-v", "error", "-of", "json", "-show_streams", "-show_format", path)
    )


def video(tools, path, seconds=2, multi=False, still=None):
    picture_input = (
        ["-loop", "1", "-i", still] if still else ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25"]
    )
    inputs = [*picture_input, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"]
    mapping = ["-map", "0:v", "-map", "1:a"]
    if multi:
        sub = write(path.with_suffix(".srt"), SUB)
        inputs += ["-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000", "-i", sub]
        mapping += [
            "-map",
            "2:a",
            "-map",
            "3:s",
            "-metadata:s:a:0",
            "language=eng",
            "-metadata:s:a:1",
            "language=spa",
            "-c:s",
            "srt",
        ]
    ffmpeg(
        tools,
        *inputs,
        *mapping,
        "-t",
        seconds,
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-threads",
        "2",
        "-c:a",
        "aac",
        "-metadata",
        "title=Colour bars",
        path,
    )
    return path


def convert_fixture(paths, route, tools, work, options=None, *, isolated=False, report=quiet):
    """Run the worker in-process for generated inputs, or the actual IPC client."""
    if not isinstance(paths, (list, tuple)):
        paths = [paths]
    records = [p if isinstance(p, Info) else detect(p, tools) for p in paths]
    directory = work.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    req = Request(records, route, str(directory), options=options or {})
    if isolated:
        return client.convert(req, tools, report=report, timeout=240)
    import time

    started = time.monotonic()
    with chdir(directory):
        data = convert(req, tools, directory, report)
    path = directory / ("result." + data.pop("extension"))
    return Result(str(path), path.stat().st_size, time.monotonic() - started, **data)


def rich_document(path):
    from docx import Document
    from docx.shared import Inches

    doc = Document()
    doc.add_heading("Quarterly report", 1)
    doc.sections[0].header.paragraphs[0].text = "Office fixture"
    doc.sections[0].footer.paragraphs[0].text = "End of report"
    doc.add_paragraph("Café and multilingual text.").add_run(" Important.").bold = True
    table = doc.add_table(rows=2, cols=2, style="Table Grid")
    for row, items in zip(table.rows, [("Product", "Total"), ("Apricots", "829")], strict=True):
        for cell, text in zip(row.cells, items, strict=True):
            cell.text = text
    doc.add_picture(str(picture(path.with_suffix(".png"))), width=Inches(2))
    doc.add_page_break()
    doc.add_heading("Appendix", 2)
    doc.add_paragraph("Second page includes page token 7831.")
    doc.save(path)
    return path


def slides(path):
    from pptx import Presentation

    deck = Presentation()
    for title in ("First slide", "Second slide"):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        slide.shapes.placeholders[1].text = "Presentation sample 781"
    deck.save(path)
    return path


def spreadsheet(path):
    from openpyxl import Workbook

    wb = Workbook()
    s = wb.active
    s.title = "Order"
    s.append(["Item", "Units", "Price", "Total"])
    s.append(["Apricots", 12, 4, "=B2*C2"])
    wb.save(path)
    wb.close()
    return path


def cpio(path, entries):
    """Generate a newc archive in memory for controlled input and portable checks."""
    import stat

    data = bytearray()
    for ino, (name, content, *mode) in enumerate([*entries, ("TRAILER!!!", b"")], 1):
        raw = name.encode("ascii") + b"\0"
        fields = (
            ino,
            mode[0] if mode else stat.S_IFREG | 0o644,
            0,
            0,
            1,
            0,
            len(content),
            0,
            0,
            0,
            0,
            len(raw),
            0,
        )
        data.extend(("070701" + "".join(f"{value:08x}" for value in fields)).encode("ascii"))
        for part in (raw, content):
            data.extend(part)
            data.extend(bytes(-len(data) % 4))
    path.write_bytes(data)
    return path


def mosaic_dng(path, orientation=1):
    """Generate a small uncompressed RGGB image in a classic little endian TIFF directory."""
    import numpy as np

    width, height = 256, 144
    rows, cols = np.indices((height, width))
    base = 100 + 6 * cols + 2 * rows
    mosaic = np.where((cols % 2 == 0) & (rows % 2 == 0), base + 170, base)
    mosaic = np.where((cols % 2 == 1) & (rows % 2 == 1), base + 350, mosaic)
    samples = mosaic.astype("<u2").tobytes()
    entries = {}

    def field(tag, kind, *data):
        code = {1: "B", 2: "B", 3: "H", 4: "I", 5: "II", 10: "ii"}[kind]
        entries[tag] = (
            kind,
            len(data) // len(code),
            struct.pack("<" + code * (len(data) // len(code)), *data),
        )

    for key, value in (
        (254, 0),
        (256, width),
        (257, height),
        (273, 4096),
        (278, height),
        (279, len(samples)),
        (50717, 4095),
    ):
        field(key, 4, value)
    for key, value in (
        (258, 16),
        (259, 1),
        (262, 32803),
        (274, orientation),
        (277, 1),
        (284, 1),
        (50711, 1),
        (50714, 64),
        (50778, 21),
    ):
        field(key, 3, value)
    field(271, 2, *b"Generated\0")
    field(272, 2, *b"Generated sensor\0")
    field(33421, 3, 2, 2)
    field(33422, 1, 0, 1, 1, 2)
    field(50706, 1, 1, 4, 0, 0)
    field(50707, 1, 1, 1, 0, 0)
    field(50708, 2, *b"UC test sensor\0")
    field(50710, 1, 0, 1, 2)
    matrix = (3240, -1537, -499, -969, 1876, 42, 56, -204, 1057)
    field(50721, 10, *(x for num in matrix for x in (num, 1000)))
    field(50728, 5, 1, 2, 1, 1, 2, 3)
    directory = bytearray(b"II*\0\x08\0\0\0" + struct.pack("<H", len(entries)))
    base_pos = 10 + 12 * len(entries) + 4
    aux = bytearray()
    for key, (kind, count, data) in sorted(entries.items()):
        directory += struct.pack("<HHI", key, kind, count)
        if len(data) <= 4:
            directory += data.ljust(4, b"\0")
        else:
            directory += struct.pack("<I", base_pos + len(aux))
            aux += data + bytes(len(data) % 2)
    directory += bytes(4) + aux
    assert len(directory) <= 4096
    path.write_bytes(directory.ljust(4096, b"\0") + samples)
    return path
