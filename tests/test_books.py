"""Generate historical containers independently of application encoders."""

import io
import struct
import zipfile
from itertools import pairwise
from pathlib import Path

import pytest
from lxml import html

from converter.detect import detect
from converter.domain import Problem
from converter.engines import books
from converter.registry import routes

from . import factory


def palm_fixture(
    path, data, *, compression=1, expected=None, mobi=True, flags=0, encrypted=False, version=6
):
    length = len(data) if expected is None else len(expected)
    main = struct.pack(">HHIHHHH", compression, 0, length, 1, 4096, int(encrypted), 0)
    if mobi:
        main += b"MOBI" + struct.pack(">5I", 228, 2, 65001, 1, version)
        main = main.ljust(168, b"\0") + b"\xff" * 4
        main = main.ljust(240, b"\0") + flags.to_bytes(4)
    ident = b"BOOKMOBI" if mobi else b"TEXtREAd"
    pdb = b"Lesson".ljust(60, b"\0") + ident + bytes(8) + b"\0\x02"
    table = struct.pack(">IIIIH", 96, 1, 96 + len(main), 2, 0)
    path.write_bytes(pdb + table + main + data)
    return path


def test_legacy_compressed_text_and_pairs(tmp_path, run_job, engines):
    text = "ABCABCABC ABC café"
    # Two-byte match, space-letter pair and literal run.
    packed = b"ABC\x80\x1b\xc1BC\xe3af\x01\xe9"
    src = palm_fixture(
        tmp_path / "mislabeled.pdf", packed, expected=text.encode("cp1252"), compression=2, mobi=False
    )
    assert detect(src, engines).fmt == "pdb"
    assert Path(run_job(src, "document:txt").path).read_text("utf-8") == text
    assert books.palm_unpack(b"a\x80\x0f", 11) == b"a" * 11


def test_unprotected_mobi_legacy_markup(tmp_path, engines, run_job):
    content = (
        "<html><head><title>Example</title></head><body><h1>The orchard</h1>"
        "<p>Café and 東京</p><p>Counting oranges.</p>"
        '<script>ignored()</script><img src="https://example.invalid/image"/></body></html>'
    ).encode()
    path = palm_fixture(tmp_path / "lesson.azw", content + b"\x00extra\x86", expected=content, flags=3)
    info = detect(path, engines)
    assert info.fmt == "mobi" and info.details["encoding"] == "utf-8"
    assert {"document:txt", "narrate:wav", "document:epub"} <= {r.key for r in routes(info, engines)}
    text = Path(run_job(path, "document:txt").path).read_text("utf-8")
    assert "Café and 東京" in text and "ignored" not in text
    with zipfile.ZipFile(run_job(path, "document:epub").path) as book:
        contents = [book.read(n) for n in book.namelist() if n.endswith(".xhtml")]
        assert not any(b"example.invalid" in data or b"ignored()" in data for data in contents)
        assert any("Counting oranges" in html.fromstring(data).text_content() for data in contents)


@pytest.mark.parametrize(
    "options,category",
    [
        (dict(encrypted=True), "protected"),
        (dict(compression=17480), "feature"),
        (dict(version=8), "feature"),
        (dict(expected=b"X" * 4200), "corrupt"),
    ],
)
def test_incompatible_mobi_metadata(tmp_path, engines, options, category):
    src = palm_fixture(tmp_path / "book", b"Sample", **options)
    with pytest.raises(Problem) as e:
        detect(src, engines)
    assert e.value.code == category


@pytest.mark.parametrize("packed", [b"\x80", b"\x80\x00", b"xx\x80\x21", b"\x06yz", b"a\x80\x0f"])
def test_invalid_references_and_expansion(packed):
    with pytest.raises(Problem):
        books.palm_unpack(packed, 6)


@pytest.mark.parametrize("payload,flags", [(b"test\x00", 2), (b"a\x03", 1), (b"abc\xff", 2)])
def test_invalid_mobi_trailer(payload, flags):
    with pytest.raises(Problem):
        books.body_bytes(payload, flags)


def test_tcr_dictionary_and_bytes(tmp_path, engines, run_job):
    text = b"Once upon a time.\nOnce upon a time."
    entries = [b"Once upon ", b"a time.", b"\n"] + [b""] * 253
    path = tmp_path / "book"
    path.write_bytes(
        b"!!8-Bit!!" + b"".join(bytes([len(e)]) + e for e in entries) + bytes([0, 1, 2, 0, 1])
    )
    assert detect(path, engines).fmt == "tcr"
    assert Path(run_job(path, "document:txt").path).read_bytes() == text
    path.write_bytes(path.read_bytes() + b"\xff")
    with pytest.raises(Problem, match="Undefined"):
        run_job(path, "document:txt")


@pytest.mark.parametrize("fmt", ["pdb", "tcr"])
def test_legacy_codecs_reconstructed_by_test_reader(tmp_path, engines, run_job, fmt):
    body = "A short lesson, café and twenty apples. A line in 日本語.\n" * 327
    source = factory.write(tmp_path / "text.txt", body)
    out = run_job(source, "book:" + fmt, book_encoding="utf-8")
    assert out.verification["verified_bytes"] == len(body.encode())
    payload = Path(out.path).read_bytes()
    if fmt == "pdb":
        assert payload[60:68] == b"TEXtREAd"
        count = int.from_bytes(payload[76:78])
        offsets = [int.from_bytes(payload[78 + 8 * i : 82 + 8 * i]) for i in range(count)] + [
            len(payload)
        ]
        assert count > 3 and offsets[1] - offsets[0] == 16
        restored = b"".join(payload[a:b] for a, b in pairwise(offsets[1:]))
    else:
        stream = io.BytesIO(payload)
        assert stream.read(9) == b"!!8-Bit!!"
        table = [stream.read(ord(stream.read(1))) for _ in range(256)]
        restored = b"".join(table[i] for i in stream.read())
        assert len(payload) < len(restored) * 0.7
    assert restored.decode() == body
    assert detect(out.path, engines).fmt == fmt
    assert Path(run_job(out.path, "document:txt").path).read_text("utf-8") == body
    with pytest.raises(Problem) as e:
        run_job(source, "book:" + fmt)
    assert e.value.code == "encoding"
