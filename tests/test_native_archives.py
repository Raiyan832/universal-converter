"""Ordinary files generated locally or decoded from the pinned upstream test suite."""

from __future__ import annotations

import binascii
import hashlib
import io
import json
import os
import stat
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path

import pytest
from PIL import Image

from converter import native_archive, registry
from converter.detect import detect
from converter.domain import Problem

from .factory import cpio


def rar(path, entries):
    # Small static fixture with the RAR 4 stored method and Unix attributes.
    def header(kind, flags=0, extra=b""):
        body = struct.pack("<BHH", kind, flags, 7 + len(extra)) + extra
        return struct.pack("<H", zlib.crc32(body) & 65535) + body

    buf = bytearray(b"Rar!\x1a\x07\x00" + header(0x73, 0, bytes(6)))
    for name, data in entries:
        raw = name.encode("ascii")
        meta = struct.pack(
            "<IIBIIBBHI",
            len(data),
            len(data),
            3,
            zlib.crc32(data),
            0x50210000,
            20,
            0x30,
            len(raw),
            stat.S_IFREG | 0o644,
        )
        buf.extend(header(0x74, 0x8000, meta + raw))
        buf.extend(data)
    buf.extend(header(0x7B))
    path.write_bytes(buf)
    return path


def png(color):
    stream = io.BytesIO()
    Image.new("RGB", (90, 120), color).save(stream, "PNG")
    return stream.getvalue()


@pytest.fixture
def reader(engines):
    if not engines.get("libarchive"):
        pytest.skip("Optional private libarchive is unavailable")
    return engines


def test_missing_reader_reports_specific_dependency(tmp_path, engines):
    path = rar(tmp_path / "renamed.bin", [("note.txt", b"abc")])
    tools = {**engines, "libarchive": ""}
    info = detect(path, tools)
    assert info.fmt == "rar"
    with pytest.raises(Problem, match="libarchive") as err:
        registry.match(info, "archive:zip", tools)
    assert err.value.code == "dependency"


def test_pdf_inside_zip(tmp_path, engines, ruled_pdf):
    path = tmp_path / "無題"
    with zipfile.ZipFile(path, "w") as z:
        z.write(ruled_pdf, "doc.pdf")
    assert detect(path, engines).fmt == "zip"


def test_book_pages_and_comic_conversion(tmp_path, reader, run_job):
    import pypdfium2 as pdfium

    green, red = (0, 255, 0), (255, 0, 0)
    path = rar(
        tmp_path / "Volumen 一.cbr",
        [("pages/10.png", png(red)), ("pages/2.png", png(green)), ("info.txt", b"title")],
    )
    original = path.read_bytes()
    info = detect(path, reader)
    assert (info.kind, info.fmt, info.details["pages"]) == ("comic", "cbr", 2)
    with zipfile.ZipFile(run_job(path, "comic:cbz").path) as z:
        assert z.namelist() == ["page-00001.png", "page-00002.png"]
        assert [Image.open(io.BytesIO(z.read(n))).getpixel((0, 0)) for n in z.namelist()] == [green, red]
    with Image.open(run_job(path, "comic:tiff", pages="2,1").path) as image:
        assert image.n_frames == 2 and image.getpixel((0, 0)) == red
        image.seek(1)
        assert image.getpixel((0, 0)) == green
    with pdfium.PdfDocument(run_job(path, "comic:pdf", pages="2").path) as doc:
        assert len(doc) == 1
        assert doc[0].render().to_pil().convert("RGB").getpixel((5, 5))[0] >= 245
    assert not list(tmp_path.rglob("comic-*"))
    assert path.read_bytes() == original


def test_comic_cleanup_after_bad_picture(tmp_path, reader, run_job):
    path = rar(tmp_path / "misnamed", [("page.png", b"invalid")])
    assert detect(path, reader).fmt == "cbr"
    with pytest.raises(Problem):
        run_job(path, "comic:cbz")
    assert not list(tmp_path.rglob("comic-*"))


@pytest.mark.parametrize("make", [cpio, rar])
def test_inventory_and_bytes(tmp_path, reader, make, run_job):
    files = [("doc.pdf", b"%PDF-1.7\n"), ("folder/two", bytes(range(256)) * 9071), ("empty", b"")]
    path = make(tmp_path / "unknown.txt", files)
    info = detect(path, reader)
    assert info.fmt == make.__name__ and info.warnings
    table = json.loads(Path(run_job(path, "manifest:json").path).read_text("utf-8"))
    assert table == [
        dict(path=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()) for name, data in files
    ]
    with zipfile.ZipFile(run_job(path, "archive:zip").path) as z:
        assert {n: z.read(n) for n in z.namelist()} == dict(files)


@pytest.mark.parametrize(
    "entries",
    [
        [("../unexpected", b"never")],
        [("a", b"a"), ("A", b"b")],
        [("link", b"file", stat.S_IFLNK | 0o777)],
        [("file", b"", stat.S_IFIFO | 0o600)],
        [("dir/AUX.txt", b"x")],
    ],
)
def test_unsafe_entries_rejected(tmp_path, reader, entries):
    with pytest.raises(Problem) as err:
        detect(cpio(tmp_path / "sample", entries), reader)
    assert err.value.code == "unsafe"


@pytest.mark.parametrize("key", ["MAX_EXPANDED", "MAX_MEMBERS"])
def test_budgets(tmp_path, reader, monkeypatch, key):
    monkeypatch.setattr(native_archive, key, 1)
    path = cpio(tmp_path / "archive", [("a", b"a"), ("b", b"b")])
    with pytest.raises(Problem) as err:
        detect(path, reader)
    assert err.value.code == "limit"


def test_rar_bad_crc(tmp_path, reader, run_job):
    path = rar(tmp_path / "book", [("a.txt", b"Alpha")])
    path.write_bytes(path.read_bytes().replace(b"Alpha", b"Bravo"))
    with pytest.raises(Problem) as err:
        run_job(path, "archive:zip")
    assert err.value.code == "corrupt"


@pytest.mark.parametrize("fmt, expected", [("iso9660", "iso"), ("xar", "xar")])
def test_system_generated_images(tmp_path, reader, run_job, fmt, expected):
    tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
    if not tar.is_file():
        pytest.skip("Windows test fixture writer missing")
    content = "Hello world\nこんにちは".encode()
    (tmp_path / "note.txt").write_bytes(content)
    path = tmp_path / "sample"
    subprocess.run([str(tar), "-cf", "sample", "--format", fmt, "note.txt"], cwd=tmp_path, check=True)
    assert detect(path, reader).fmt == expected
    with zipfile.ZipFile(run_job(path, "archive:zip").path) as z:
        assert z.read("note.txt") == content


def upstream(tmp_path, name):
    """Read only named ordinary samples from the verified source ZIP. Never fetch in tests."""
    from scripts.prepare_archive import CACHE, SOURCES, VERSION, digest

    url, sha = SOURCES["libarchive"]
    package = CACHE / url.rsplit("/", 1)[1]
    if not package.is_file():
        pytest.skip("Optional upstream archive samples unavailable")
    assert digest(package) == sha
    with zipfile.ZipFile(package) as z:
        rows = z.read(f"libarchive-{VERSION}/libarchive/test/test_read_format_{name}.uu").splitlines()
    assert rows[0].startswith(b"begin ") and rows[-1] == b"end"
    path = tmp_path / "無題"
    path.write_bytes(b"".join(binascii.a2b_uu(line) for line in rows[1:-1]))
    return path


def numbers(n, extra):
    return b"".join(struct.pack("<I", max(0, i * i - 3 * i + 1 + extra)) for i in range(1, n + 1))


@pytest.mark.parametrize(
    "name, expected",
    [
        ("rar5_stored.rar", {"helloworld.txt": b"hello libarchive test suite!\n"}),
        ("rar5_compressed.rar", {"test.bin": numbers(300, 0)}),
        ("rar5_multiple_files_solid.rar", {f"test{i}.bin": numbers(1024, i) for i in range(1, 5)}),
        ("lha_filename_cp932.lzh", {"漢字.txt": "漢字かな".encode("cp932"), "表.txt": b"list"}),
    ],
)
def test_reference_archives(tmp_path, reader, run_job, name, expected):
    path = upstream(tmp_path, name)
    with zipfile.ZipFile(run_job(path, "archive:zip").path) as z:
        assert {n: z.read(n) for n in z.namelist()} == expected


@pytest.mark.parametrize("id", [1, 2, 3])
def test_cabinet(tmp_path, reader, run_job, id):
    path = upstream(tmp_path, f"cab_{id}.cab")
    with zipfile.ZipFile(run_job(path, "archive:zip").path) as z:
        assert z.read("empty") == b""
        assert z.read("dir1/file1") == b" " * 26 + b"file 1 contents\n" + b"hello\n" * 3
        assert z.read("dir2/file2") == b" " * 26 + b"file 2 contents\n" + b"hello\n" * 6
        if id != 1:
            assert z.read("zero") == bytes(33000)


@pytest.mark.parametrize(
    "sample,code",
    [
        ("rar5_solid_encrypted.rar", "encrypted"),
        ("rar_encryption_data.rar", "encrypted"),
        ("lha_lh6.lzh", "unsafe"),
        ("lha_lh7.lzh", "unsafe"),
    ],
)
def test_protection_and_links(tmp_path, reader, sample, code):
    with pytest.raises(Problem) as err:
        detect(upstream(tmp_path, sample), reader)
    assert err.value.code == code


def test_unix_ar(tmp_path, reader, run_job):
    path = tmp_path / "data"
    data = bytearray(b"!<arch>\n")
    for name, raw in [("one.bin", b"entry"), ("no", b"data")]:
        data.extend(f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(raw):<10}\x60\n".encode())
        data.extend(raw + b"\n" * (len(raw) % 2))
    path.write_bytes(data)
    with zipfile.ZipFile(run_job(path, "archive:zip").path) as z:
        assert {n: z.read(n) for n in z.namelist()} == {"one.bin": b"entry", "no": b"data"}
