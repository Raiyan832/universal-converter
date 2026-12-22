"""Small tracker modules with one original looped sine sample."""

from __future__ import annotations

import math
import struct


def loop():
    return bytes(round(100 * math.sin(2 * math.pi * i / 32)) % 256 for i in range(32))


def mod():
    header = bytearray(b"UC tracker test".ljust(20, b"\x00"))
    for i in range(31):
        header += struct.pack(
            ">22sHBBHH",
            b"Tone" if i == 0 else b"",
            16 if i == 0 else 0,
            0,
            64 if i == 0 else 0,
            0,
            16 if i == 0 else 1,
        )
    header += b"\x01\x7f" + bytes(128) + b"M.K."
    rows = bytearray(1024)
    for i, period in enumerate([428, 339, 285, 214]):
        struct.pack_into(">HBB", rows, i * 256, period, 0x10, 0)
    return header + rows + loop()


def xm():
    header = (
        b"Extended Module: "
        + b"UC tracker test".ljust(20, b"\0")
        + b"\x1a"
        + b"Generated".ljust(20, b"\0")
        + struct.pack("<HI8H", 0x104, 276, 1, 0, 2, 1, 1, 1, 6, 125)
        + bytes(256)
    )
    pattern = bytearray(64 * 2 * 5)
    for i, note in enumerate([49, 53, 56, 61]):
        struct.pack_into("BB", pattern, i * 16 * 10, note, 1)
    pattern = struct.pack("<IBHH", 9, 0, 64, len(pattern)) + pattern
    instrument = struct.pack("<I22sBHI", 263, b"Sine", 0, 1, 40).ljust(263, b"\0")
    sample = struct.pack("<IIIBbBBbB22s", 32, 0, 32, 64, 0, 1, 128, 0, 0, b"Tone")
    waveform = loop()
    delta = bytes((b - a) % 256 for a, b in zip(b"\0" + waveform[:-1], waveform, strict=True))
    return header + pattern + instrument + sample + delta


def s3m():
    header = bytearray(112)
    struct.pack_into(
        "<28sBB2x6H4s6B",
        header,
        0,
        b"UC tracker test",
        26,
        16,
        2,
        1,
        1,
        0,
        0x1320,
        2,
        b"SCRM",
        64,
        6,
        125,
        176,
        0,
        0,
    )
    header[64:96] = bytes([0, 8] + [255] * 30)
    struct.pack_into("<BBHH", header, 96, 0, 255, 7, 12)
    sample = struct.pack(
        "<B12sxH3IB2xBI12x28s4s", 1, b"SINE.RAW", 18, 32, 0, 32, 64, 1, 8363, b"Tone", b"SCRS"
    )
    rows = bytearray()
    for row in range(64):
        if not row % 16:
            rows.extend([0x20, (0x40, 0x44, 0x47, 0x50)[row // 16], 1])
        rows.append(0)
    pattern = struct.pack("<H", len(rows) + 2) + rows
    return (header + sample + pattern).ljust(288, b"\0") + bytes(x ^ 128 for x in loop())


def it():
    header = bytearray(208)
    struct.pack_into(
        "<4s26sBB8H6B",
        header,
        0,
        b"IMPM",
        b"UC tracker test",
        4,
        16,
        2,
        0,
        1,
        1,
        0x214,
        0x214,
        1,
        0,
        128,
        64,
        6,
        125,
        128,
        0,
    )
    header[64:128] = bytes([32] * 64)
    header[128:192] = bytes([64] * 64)
    struct.pack_into("<BBII", header, 192, 0, 255, 208, 288)
    sample = struct.pack(
        "<4s12s4B26sBB7I4x",
        b"IMPS",
        b"SINE.RAW",
        0,
        64,
        17,
        64,
        b"Tone",
        1,
        32,
        32,
        0,
        32,
        8363,
        0,
        0,
        384,
    )
    rows = bytearray()
    for row in range(64):
        if not row % 16:
            rows.extend([0x81, 3, (60, 64, 67, 72)[row // 16], 1])
        rows.append(0)
    pattern = struct.pack("<HH4x", len(rows), 64) + rows
    return (header + sample + pattern).ljust(384, b"\0") + loop()


def multisong():
    original = it()
    data = bytearray(original)
    struct.pack_into("<HHHH", data, 32, 4, 0, 1, 2)
    struct.pack_into("<4BIII", data, 192, 0, 255, 1, 255, 208, 288, len(data))
    second = bytearray(original[288:376])
    for i in range(4):
        second[8 + 20 * i + 2] += 12
    return data + second
