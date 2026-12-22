"""Broadcast fixtures independently assembled from field positions and frame bytes."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from converter import registry
from converter.detect import detect
from converter.domain import Problem

from .factory import write


def stl_sample(path, blocks, *, origin=b"10000000", table=b"00", fps=25):
    head = bytearray(1024 * b" ")
    head[:14] = b"437STL" + str(fps).encode() + b".010" + table
    head[238:243] = f"{len(blocks):05d}".encode()
    head[255:264] = b"1" + origin
    head[272:274] = b"11"
    path.write_bytes(head + b"".join(blocks))
    return path


def record(no, text, extension=255, start=(10, 0, 3, 3), end=(10, 0, 6, 10), comment=0):
    hdr = struct.pack("<BHBB", 0, no, extension, 0) + bytes(start) + bytes(end) + bytes([20, 2, comment])
    return hdr + text.ljust(112, b"\x8f")


def text_of(result):
    return json.loads(Path(result.path).read_text("utf-8"))["segments"]


def test_ebu_binary_reader_and_clock(tmp_path, engines, run_job):
    src = stl_sample(
        tmp_path / "no-extension",
        [
            record(1, b"private", 254),
            record(1, b"\x80Caf\xc2e\x81\x8aRd. \xa420"),
            record(2, b"comment", comment=1),
        ],
    )
    info = detect(src, engines)
    assert (info.kind, info.fmt) == ("subtitle", "stl")
    assert info.details["programme_start"] == 36000
    assert any(
        f.key == "programme_time"
        for f in registry.fields(info, registry.match(info, "captions:srt", engines), engines)
    )
    assert text_of(run_job(src, "captions:json")) == [
        {"start": 3.12, "end": 6.4, "text": "Café\nRd. $20"}
    ]
    full = text_of(run_job(src, "captions:json", programme_time=False))
    assert full[0]["start"] == 36003.12
    assert "Café" in Path(run_job(src, "captions:vtt").path).read_text("utf-8")


def test_clock_rollover(tmp_path, run_job):
    src = stl_sample(
        tmp_path / "crossing.stl",
        [
            record(1, b"First", start=(23, 59, 59, 0), end=(0, 0, 1, 0)),
            record(2, b"Second", start=(0, 0, 3, 0), end=(0, 0, 4, 0)),
        ],
        origin=b"23595500",
    )
    times = text_of(run_job(src, "captions:json"))
    assert [(c["start"], c["end"]) for c in times] == [(4, 6), (8, 9)]


@pytest.mark.parametrize(
    "text,table",
    [("Café £2.99\nÀ bientôt", "00"), ("Тест 4", "01"), ("مرحبا", "02"), ("Αθήνα", "03"), ("שלום", "04")],
)
def test_character_tables(tmp_path, run_job, text, table):
    src = write(tmp_path / "sub.srt", "1\n00:00:01,200 --> 00:00:02,700\n" + text + "\n")
    file = run_job(src, "captions:stl", stl_fps=30)
    raw = Path(file.path).read_bytes()
    assert len(raw) == 1152
    assert raw[3:11] == b"STL30.01" and raw[12:14].decode() == table
    assert raw[238:248] == b"0000100001"
    assert raw[264:272] == b"00000106" and raw[1029:1037] == bytes([0, 0, 1, 6, 0, 0, 2, 21])
    assert raw[1024:1029] == b"\0\x01\0\xff\0" and raw[-1] == 143
    if table == "00":
        assert raw[1040:].startswith(b"Caf\xc2e \xa32.99\x8a\xc1A bient\xc3ot")
    assert text_of(run_job(file.path, "captions:json")) == [{"start": 1.2, "end": 2.7, "text": text}]


def test_extension_boundary(tmp_path, run_job):
    # Byte 111 is an accent. Its letter is the first byte of the extension.
    text = "X" * 89 + "\n" + "Y" * 21 + "é."
    source = write(tmp_path / "cue.srt", "1\n00:00:05,000 --> 00:00:07,000\n" + text + "\n")
    result = run_job(source, "captions:stl")
    data = Path(result.path).read_bytes()
    assert len(data) == 1280 and data[238:248] == b"0000200001"
    assert data[1027] == 0 and data[1155] == 255
    assert data[1151] == 0xC2 and data[1168:1171] == b"e.\x8f"
    assert text_of(run_job(result.path, "captions:json"))[0]["text"] == text


def test_invalid_stl_input(tmp_path, run_job):
    for idx, blocks in enumerate(
        (
            [record(1, b"broken", 1)],
            [record(1, b"broken", 0)],
            [record(3, b"bad \xc2")],
            [record(1, b"wrong time", start=(10, 0, 3, 25))],
            [record(1, b"text", 0), record(2, b"second")],
            [record(1, b"impossible", end=(10, 0, 1, 0))],
        )
    ):
        src = stl_sample(tmp_path / f"{idx}.stl", blocks)
        with pytest.raises(Problem):
            run_job(src, "captions:json")
    item = stl_sample(tmp_path / "cut.stl", [record(1, b"safe")])
    item.write_bytes(item.read_bytes()[:-1])
    with pytest.raises(Problem, match="complete"):
        detect(item, {})


@pytest.mark.parametrize("text", ["Column " * 17, "東京 café", "Αθήνα Привет", "👋"])
def test_no_lossy_substitution_or_overflow(tmp_path, run_job, text):
    file = write(tmp_path / "cue.srt", "1\n00:00:01,000 --> 00:00:02,000\n" + text + "\n")
    with pytest.raises(Problem) as err:
        run_job(file, "captions:stl")
    assert err.value.code == "feature"
    assert text.strip() in Path(run_job(file, "captions:vtt").path).read_text("utf-8")


SCC = "Scenarist_SCC V1.0\n\n"


def test_select_scc_channel_and_display_frames(tmp_path, engines, run_job):
    source = write(
        tmp_path / "misnamed.txt",
        SCC + "00:00:00:00\t9420 9420 94e0 94e0 c8e9 942f 942f\n\n"
        "00:00:01:00\t1c20 1c20 1ce0 1ce0 c279 e580 1c2f 1c2f\n\n"
        "00:00:03:00\t942c 942c 1c2c 1c2c\n",
    )
    info = detect(source, engines)
    assert (info.kind, info.fmt) == ("subtitle", "scc")
    assert any(
        f.key == "scc_channel"
        for f in registry.fields(info, registry.match(info, "captions:json", engines), engines)
    )
    (first,) = text_of(run_job(source, "captions:json"))
    assert first["text"] == "Hi"
    assert first["start"] == pytest.approx(5 * 1001 / 30000, abs=0.0001)
    assert first["end"] == pytest.approx(3.003)
    (second,) = text_of(run_job(source, "captions:json", scc_channel=2))
    assert second["text"] == "Bye"
    assert second["start"] == pytest.approx(36 * 1001 / 30000, abs=0.0001)
    assert second["end"] == pytest.approx(92 * 1001 / 30000, abs=0.0001)


def test_scc_rollup_and_painted_text(tmp_path, run_job):
    source = write(
        tmp_path / "roll.scc",
        SCC + "00:00:00;00\t9425 9425 c8e9\n\n00:00:01;00\t94ad 94ad c279 e580\n\n"
        "00:00:02;00\t942c 942c 9429 9429 c8e9 94a1 94a1 6180\n",
    )
    result = run_job(source, "captions:json")
    cues = text_of(result)
    assert [c["text"] for c in cues] == ["Hi", "Bye", "Ha"]
    assert cues[0]["end"] == 1.001
    assert cues[-1]["estimated_end"]
    assert any("estimated" in warning for warning in result.warnings)
    with pytest.raises(Problem, match="CC2"):
        run_job(source, "captions:txt", scc_channel=2)


@pytest.mark.parametrize(
    "index,stamp",
    [
        (1799, "00:00:59;29"),
        (1800, "00:01:00;02"),
        (3598, "00:02:00;02"),
        (17981, "00:09:59;29"),
        (17982, "00:10:00;00"),
        (107892, "01:00:00;00"),
        (2589407, "23:59:59;29"),
    ],
)
def test_drop_frame_numbers(index, stamp):
    from converter.engines import scc

    assert scc.stamp(index, True) == stamp
    assert scc.parse_clock(scc.LINE.fullmatch(stamp + "\t9420")) == index
    assert scc.stamp(108000, False) == "01:00:00:00"


@pytest.mark.parametrize("drop", [True, False])
def test_scc_export_decoded_by_ffmpeg(tmp_path, run_job, multimedia, drop):
    from .factory import ffmpeg

    content = (
        "1\n00:00:02,000 --> 00:00:04,000\nCafé music\nTrès çÁ ê Î ö * ♪♪\n\n"
        "2\n00:00:06,000 --> 00:00:07,000\nNext line.\n\n"
        "3\n00:00:07,000 --> 00:00:09,000\nAnd now...\n"
    )
    source = write(tmp_path / "lines.srt", content)
    result = run_job(source, "captions:scc", drop_frame=drop)
    raw = Path(result.path).read_bytes()
    assert raw.startswith(b"Scenarist_SCC V1.0\r\n\r\n")
    assert (b"00:00:02;00" if drop else b"00:00:02:00") + b"\t942f 942f" in raw
    for line in raw.splitlines()[1:]:
        for word in line.split()[1:]:
            assert all(n.bit_count() % 2 for n in bytes.fromhex(word.decode()))
    decoded = ffmpeg(multimedia, "-i", result.path, "-f", "srt", "pipe:1").decode("utf-8")
    for text in ("Café music\nTrès çÁ ê Î ö * ♪♪", "Next line.", "And now..."):
        assert text in decoded
    assert "00:00:02,000 --> 00:00:04,000" in decoded
    assert "00:00:06,000 --> 00:00:07,000" in decoded
    assert "00:00:07,000 --> 00:00:09,000" in decoded


def test_clear_while_loading_and_wrapping(tmp_path, run_job):
    source = write(
        tmp_path / "gap.srt",
        "1\n00:00:01,200 --> 00:00:03,500\nHello\n\n"
        "2\n00:00:03,750 --> 00:00:06,200\nA long line with lots of words which must wrap onto the next row\n",
    )
    result = run_job(source, "captions:scc")
    assert any("wrapped" in warning for warning in result.warnings)
    a, b = text_of(run_job(result.path, "captions:json"))
    assert abs(a["end"] - 3.50) < 0.017 and abs(b["start"] - 3.75) < 0.017
    assert max(map(len, b["text"].splitlines())) <= 32
    assert (
        b["text"].replace("\n", " ") == "A long line with lots of words which must wrap onto the next row"
    )
    with pytest.raises(Problem, match="32 characters"):
        run_job(source, "captions:scc", scc_wrap=False)


@pytest.mark.parametrize(
    "lines",
    [
        "00:01:00;01\t9420 9420 c8e9 942f 942f",
        "00:00:00:30\t9420 9420 c8e9 942f 942f",
        "00:00:00:00\t9420 9420 c8e9 942f 942f\n00:00:00:04\t942c 942c",
        "00:00:00:00\t9420 9420 c8e9 942f 942f\n00:00:01;00\t942c 942c",
        "00:00:00;00\t9420 9420 c8e9 942f 942f 44zz",
        "23:59:59;29\t9420 c8e9 942f",
        "Not a record.",
    ],
)
def test_scc_invalid_record(tmp_path, run_job, lines):
    source = write(tmp_path / "broken.scc", SCC + lines)
    with pytest.raises(Problem):
        run_job(source, "captions:json")


def test_scc_parity_recovery(tmp_path, run_job):
    source = write(tmp_path / "parity.scc", SCC + "00:00:00;00\t9420 9420 4869 942f 942f\n")
    with pytest.raises(Problem, match="Parity"):
        run_job(source, "captions:json")
    assert text_of(run_job(source, "captions:json", scc_parity=False))[0]["text"] == "Hi"


@pytest.mark.parametrize(
    "body,message",
    [
        ("00:00:00,100 --> 00:00:00,700\nRed apple", "more time"),
        ("00:00:02,000 --> 00:00:02,020\nShort", "two SCC frames"),
        ("00:00:02,000 --> 00:00:04,000\nNo ♥", "cannot store"),
        ("00:00:02,000 --> 00:00:04,000\n" + "x" * 33, "32 characters"),
        ("00:00:02,000 --> 00:00:04,000\nA\n\n2\n00:00:03,000 --> 00:00:04,500\nB", "overlaps"),
        ("00:00:02,000 --> 00:00:04,000\nA\n\n2\n00:00:04,040 --> 00:00:04,500\nB", "one-frame"),
    ],
)
def test_scc_unsuitable_input(tmp_path, run_job, body, message):
    source = write(tmp_path / "timing.srt", "1\n" + body + "\n")
    with pytest.raises(Problem, match=message):
        run_job(source, "captions:scc")
    assert Path(run_job(source, "captions:vtt").path).exists()
