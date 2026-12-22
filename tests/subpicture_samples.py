"""Generated subtitle pictures with two timed presentations, no disc or movie material."""

from __future__ import annotations

import itertools
import struct

from PIL import Image, ImageDraw

from tests import factory


def picture(text, size=(500, 78)):
    bitmap = Image.new("L", size, 0)
    draw = ImageDraw.Draw(bitmap)
    draw.fontmode = "1"
    draw.text((12, 8), text, font=factory.font(43), stroke_width=3, stroke_fill=1, fill=2)
    return bitmap


def pgs_rows(im):
    data = bytearray()
    for y in range(im.height):
        row = im.crop((0, y, im.width, y + 1)).tobytes()
        for value, elements in itertools.groupby(row):
            span = len(list(elements))
            if value and span <= 2:
                data.extend(bytes([value]) * span)
            else:
                mask = 128 if value else 0
                if span > 63:
                    data.extend((0, mask | 64 | (span >> 8), span & 255))
                else:
                    data.extend((0, mask | span))
                if value:
                    data.append(value)
        data.extend((0, 0))
    return bytes(data)


def segment(pts, kind, payload):
    return struct.pack(">2sIIBH", b"PG", int(pts * 90000), 0, kind, len(payload)) + payload


def display(pts, serial, text=None):
    multiple = isinstance(text, tuple)
    images = []
    if text:
        for i, label in enumerate(text if multiple else (text,)):
            images.append((picture(label), 80, 250 + i * 90))
    pcs = struct.pack(">HHBHBBBB", 720, 480, 0x30, serial, 0x80 if text else 0, 0, 0, len(images))
    windows = bytes([len(images)])
    for slot, (image, x, y) in enumerate(images):
        pcs += struct.pack(">HBBHH", slot, slot, 0, x, y)
        windows += struct.pack(">BHHHH", slot, x, y, image.width, image.height)
    data = segment(pts, 0x16, pcs)
    if images:
        data += segment(pts, 0x17, windows)
        data += segment(
            pts, 0x14, bytes([0, 0, 0, 16, 128, 128, 0, 1, 16, 128, 128, 255, 2, 235, 128, 128, 255])
        )
        for slot, (image, _x, _y) in enumerate(images):
            body = struct.pack(">HH", image.width, image.height) + pgs_rows(image)
            obj = struct.pack(">HBB", slot, 0, 0xC0) + len(body).to_bytes(3, "big") + body
            data += segment(pts, 0x15, obj)
    return data + segment(pts, 0x80, b"")


def sup(path):
    path.write_bytes(
        display(1.25, 0, "Morning train")
        + display(3.5, 1)
        + display(4, 2, "Library opens")
        + display(6, 3)
    )
    return path


def vobsub(folder, tools):
    sub = folder / "test & 測試.sub"
    idx = sub.with_suffix(".idx")
    factory.ffmpeg(
        tools,
        "-fix_sub_duration",
        "-i",
        sup(folder / "to-dvd.sup"),
        "-map",
        "0:s:0",
        "-c:s",
        "dvdsub",
        "-f",
        "dvd",
        sub,
    )
    # Locate pack headers containing private stream 1. Both small pictures
    # fit one sector each. Do not assume any fixed number of navigation packs.
    payload = sub.read_bytes()
    offsets = [i for i in range(0, len(payload), 2048) if b"\0\0\1\xbd" in payload[i : i + 2048]]
    assert len(offsets) == 2
    text = (
        "# VobSub index file, v7 (do not modify this line!)\nsize: 720x480\n"
        "palette: 000000, 0000ff, 00ff00, ff0000, ffff00, ff00ff, 00ffff, ffffff, "
        "808000, 8080ff, 800080, 80ff80, 008080, ff8080, 555555, aaaaaa\nid: en, index: 0\n"
        f"timestamp: 00:00:01:250, filepos: {offsets[0]:09x}\n"
        f"timestamp: 00:00:04:000, filepos: {offsets[1]:09x}\n"
    )
    return factory.write(idx, text), sub
