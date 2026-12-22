"""EBU Tech 3264 subtitle exchange. Never interpret private blocks as text."""

from __future__ import annotations

import re
import struct
import unicodedata
from datetime import date
from pathlib import Path

from ..domain import Field, Problem

TABLES = {"00": "Latin", "01": "Cyrillic", "02": "Arabic", "03": "Greek", "04": "Hebrew"}
CODECS = {"01": "iso8859-5", "02": "iso8859-6", "03": "iso8859-7", "04": "iso8859-8"}
RATES = {b"STL25.01": 25, b"STL30.01": 30}
# EBU table 00 uses the older currency positions and a two-byte accent-first scheme.
LATIN = {value: chr(value) for value in range(32, 127)}
LATIN[0x24] = "¤"
for _pos, _row in (
    (0xA0, "\u00a0¡¢£$¥#§¤‘“«←↑→↓"),
    (0xB0, "°±²³×µ¶·÷’”»¼½¾¿"),
    (0xD0, "―¹®©™♪¬\u00a6\0\0\0\0⅛⅜⅝⅞"),
    (0xE0, "ΩÆĐªĦ\0ĲĿŁØŒºÞŦŊŉ"),
    (0xF0, "ĸæđðħıĳŀłøœßþŧŋ\u00ad"),
):
    LATIN.update({i: c for i, c in enumerate(_row, _pos) if c != "\0"})
ACCENTS = {
    0xC1: ("\u0300", "AEIOU"),
    0xC2: ("\u0301", "ACEILNORSUYZ"),
    0xC3: ("\u0302", "ACEGHIJOSUWY"),
    0xC4: ("\u0303", "AINOU"),
    0xC5: ("\u0304", "AEIOU"),
    0xC6: ("\u0306", "AGU"),
    0xC7: ("\u0307", "CEGIZ"),
    0xC8: ("\u0308", "AEIOUY"),
    0xCA: ("\u030a", "AU"),
    0xCB: ("\u0327", "CGKLNRST"),
    0xCD: ("\u030b", "OU"),
    0xCE: ("\u0328", "AEIU"),
    0xCF: ("\u030c", "CDELNRSTZ"),
}
PAIRS = {
    (mark, ord(letter)): unicodedata.normalize("NFC", letter + accent)
    for mark, (accent, letters) in ACCENTS.items()
    for letter in letters + letters.lower()
}
PAIRS.pop((0xC7, ord("i")), None)
PAIRS.pop((0xCB, ord("g")), None)
PAIRS[(0xC2, ord("g"))] = "ģ"
ENCODE = {c: bytes([n]) for n, c in LATIN.items()}
ENCODE.update({"#": b"#", "¤": b"$"})
ENCODE.update({c: bytes(k) for k, c in PAIRS.items()})


def fields(fps=25):
    yield Field(
        "stl_fps",
        "STL frame rate",
        fps,
        [(25, "25 fps"), (30, "30 fps")],
        section="Broadcast",
        hint="Start and end times are rounded to frames. Output uses a zero programme start.",
    )
    yield Field(
        "stl_table",
        "Character table",
        "auto",
        [("auto", "Select from cue text"), *TABLES.items()],
        section="Broadcast",
        hint="One table must cover every caption. For unrestricted Unicode use WebVTT.",
    )


def _decode(data, table):
    result = []
    i = 0
    try:
        while i < len(data):
            b = data[i]
            i += 1
            if b == 0x8A:
                result.append("\n")
            elif b < 32 or 0x7F <= b < 0xA0:
                continue
            elif table != "00":
                result.append(bytes([b]).decode(CODECS[table]))
            elif b in ACCENTS:
                result.append(PAIRS[b, data[i]])
                i += 1
            else:
                result.append(LATIN[b])
    except (KeyError, IndexError, UnicodeDecodeError) as exc:
        raise Problem(
            "Invalid or unsupported STL text for character table " + table + ".", "feature"
        ) from exc
    return "".join(result)


def _encode(text, table):
    if any(ord(c) < 32 and c != "\n" or 0x7F <= ord(c) < 0xA0 for c in text):
        raise Problem("STL captions cannot contain control characters.", "feature")
    if table == "00":
        return b"\x8a".join(b"".join(ENCODE[c] for c in line) for line in text.split("\n"))
    return text.encode(CODECS[table]).replace(b"\n", b"\x8a")


def _code(time, fps):
    hour, minute, second, frame = time
    if hour > 23 or minute > 59 or second > 59 or frame >= fps:
        raise Problem("Invalid frame time in the STL file.", "corrupt")
    return ((hour * 60 + minute) * 60 + second) * fps + frame


def _clock(frames, fps):
    secs, sub = divmod(frames, fps)
    mins, seconds = divmod(secs, 60)
    hours, minutes = divmod(mins, 60)
    if hours > 23:
        raise Problem(
            "STL clocks cannot reach 24 hours. Trim the timeline or use another format.", "feature"
        )
    return bytes([hours, minutes, seconds, sub])


def inspect(header, size):
    if len(header) < 1024 or (size - 1024) % 128 or size == 1024:
        raise Problem("The STL file does not contain complete timing blocks.", "corrupt")
    fps = RATES.get(header[3:11])
    table = header[12:14].decode("ascii", "replace")
    if not fps or table not in TABLES:
        raise Problem("Unsupported EBU STL frame rate or character table.", "feature")
    if header[272:274] not in (b"11", b"  "):
        raise Problem("Multi-disk STL lists require a combined source file.", "feature")
    if header[255:256] == b"0":
        raise Problem("The STL header marks subtitle timing as unavailable.", "feature")
    blocks = (size - 1024) // 128
    if blocks > 99999:
        raise Problem("STL block count exceeds the exchange format limit.", "limit")
    expected = header[238:243].strip()
    if expected and (not expected.isdigit() or int(expected) != blocks):
        raise Problem("The STL timing block count differs from the header.", "corrupt")
    origin = header[256:264].strip() or b"00000000"
    if not re.fullmatch(rb"\d{8}", origin):
        raise Problem("Invalid STL programme start time.", "corrupt")
    frames = _code(bytes(int(origin[i : i + 2]) for i in (0, 2, 4, 6)), fps)
    return dict(
        fps=fps,
        stl_table=table,
        character_table=TABLES[table],
        blocks=blocks,
        programme_start=frames / fps,
        language_code=header[14:16].decode("ascii", "replace"),
    )


def read(path: Path, *, relative=True):
    cues = []
    with path.open("rb") as file:
        info = inspect(file.read(1024), path.stat().st_size)
        fps = info["fps"]
        origin = round(info["programme_start"] * fps) if relative else 0
        day = 86400 * fps
        first = None
        for _ in range(info["blocks"]):
            block = file.read(128)
            if len(block) != 128:
                raise Problem("Incomplete STL timing block.", "corrupt")
            ext = block[3]
            if ext == 0xFE:
                continue
            if first is None:
                first = block
                body = bytearray()
                expected = 0
            if block[:3] != first[:3] or (ext != 0xFF and (ext != expected or ext > 0xEF)):
                raise Problem(
                    "The extension blocks of an STL caption are missing or out of order.", "corrupt"
                )
            body.extend(block[16:].rstrip(b"\x8f"))
            if ext != 0xFF:
                expected += 1
                continue
            head = first
            first = None
            if head[15] == 1:  # non-display comment
                continue
            if b"\x8f" in body:
                raise Problem("Unexpected data after the end of an STL caption.", "corrupt")
            text = _decode(body, info["stl_table"]).strip()
            if not text:
                continue
            begin = _code(head[5:9], fps)
            finish = _code(head[9:13], fps)
            if finish < begin and begin - finish > day // 2:
                finish += day
            if begin < origin and origin - begin > day // 2:
                begin += day
                finish += day
            if begin < origin:
                raise Problem(
                    "A caption starts before the programme. Select the original STL clock.", "settings"
                )
            if finish <= begin:
                raise Problem("An STL caption has invalid start or end timing.", "corrupt")
            cues.append(dict(start=(begin - origin) / fps, end=(finish - origin) / fps, text=text))
        if first is not None:
            raise Problem("The last STL caption is incomplete.", "corrupt")
    return cues


def _select_table(texts, requested):
    for table in TABLES if requested == "auto" else [requested]:
        try:
            encoded = [_encode(text, table) for text in texts]
        except (KeyError, UnicodeEncodeError):
            continue
        return table, encoded
    raise Problem(
        "No selected STL character table can represent all captions. Choose WebVTT or SRT.", "feature"
    )


def write(c, cues, labeled):
    fps = c.settings.get("stl_fps", 25)
    if len(cues) > 65535:
        raise Problem("Too many subtitle numbers for one STL list.", "limit")
    texts = [
        unicodedata.normalize("NFC", labeled(cue).replace("\r\n", "\n").replace("\r", "\n"))
        for cue in cues
    ]
    if any(not text for text in texts):
        raise Problem("Remove empty captions before exporting an STL list.", "settings")
    rows = max(23, max(t.count("\n") + 1 for t in texts))
    cols = max(len(line) for text in texts for line in text.split("\n"))
    if rows > 99 or cols > 99:
        raise Problem(
            "STL needs at most 99 characters per line and 99 lines per cue. Split long captions.",
            "feature",
        )
    table, encoded = _select_table(texts, c.settings.get("stl_table", "auto"))
    total = sum(len(data) // 112 + 1 for data in encoded)
    if total > 99999:
        raise Problem("Too many timing blocks for one STL list.", "limit")
    stamp = date.today().strftime("%y%m%d")
    start = _clock(round(cues[0]["start"] * fps), fps)
    header = bytearray(b" " * 1024)
    header[:16] = f"850STL{fps}.010{table}00".encode("ascii")
    header[224:256] = f"{stamp}{stamp}00{total:05d}{len(cues):05d}001{cols:02d}{rows:02d}1".encode(
        "ascii"
    )
    header[256:274] = b"00000000" + b"".join(f"{n:02d}".encode("ascii") for n in start) + b"11"
    previous = -1
    with c.output.open("xb") as out:
        out.write(header)
        for sn, (cue, data) in enumerate(zip(cues, encoded, strict=True), 1):
            begin = round(cue["start"] * fps)
            end = round(cue["end"] * fps)
            if begin < previous:
                raise Problem("Order the captions by start time before exporting STL.", "settings")
            previous = begin
            if end <= begin:
                raise Problem(
                    f"Caption {sn} is shorter than one STL frame. Adjust the timing or rate.", "settings"
                )
            tc = _clock(begin, fps) + _clock(end, fps)
            vertical = max(0, rows - texts[sn - 1].count("\n") - 2)
            payload = data + b"\x8f"
            for idx in range(0, len(payload), 112):
                ext = idx // 112 if idx + 112 < len(payload) else 0xFF
                out.write(struct.pack("<BHBB", 0, sn, ext, 0) + tc + bytes([vertical, 2, 0]))
                out.write(payload[idx : idx + 112].ljust(112, b"\x8f"))
    c.metrics.update(fps=fps, blocks=total, character_table=TABLES[table])
    c.warn(
        "STL rounds times to frames and writes plain, centered captions. Verify layout before broadcast."
    )
