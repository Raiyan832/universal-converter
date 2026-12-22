from __future__ import annotations

import hashlib
import json
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from converter.detect import detect
from converter.domain import Problem
from converter.engines.archive import FORMATS, checked
from converter.safety import MAX_EXPANDED, check_zip

from .factory import write

FILES = {"notes/été.txt": b"summer", "stuff/cells.csv": b"i,n\n1,8\n", "empty": b""}


def source(tmp_path):
    path = tmp_path / "archive.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in FILES.items():
            z.writestr(name, data)
    return path


@pytest.mark.parametrize("fmt", sorted(FORMATS))
def test_roundtrip_ordinary_files(tmp_path, run_job, fmt):
    result = run_job(source(tmp_path), "archive:" + fmt)
    out = run_job(result.path, "archive:zip")
    with zipfile.ZipFile(out.path) as z:
        assert not z.testzip()
        assert {k: z.read(k) for k in z.namelist()} == FILES


def test_checksums(tmp_path, run_job):
    result = run_job(source(tmp_path), "manifest:json")
    rows = json.loads(Path(result.path).read_text("utf-8"))
    assert {r["path"]: r["sha256"] for r in rows} == {
        k: hashlib.sha256(v).hexdigest() for k, v in FILES.items()
    }


def test_duplicate_names(tmp_path, run_job):
    (tmp_path / "inner").mkdir()
    result = run_job(
        [write(tmp_path / "a.txt", "first"), write(tmp_path / "inner/a.txt", "second")], "pack:zip"
    )
    with zipfile.ZipFile(result.path) as z:
        assert z.read("a.txt") == b"first"
        assert z.read("a (2).txt") == b"second"


@pytest.mark.parametrize(
    "names",
    [
        ["../x"],
        ["safe/../x"],
        ["/root/name"],
        ["A", "a"],
        ["C:/x"],
        [r"a\b"],
        ["name:stream"],
        ["dir/aux.txt"],
        ["file. "],
        ["sub//file"],
    ],
)
def test_reject_ambiguous_zip_entries(tmp_path, names):
    path = tmp_path / "file.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(name, b"x")
    if names == [r"a\b"]:
        # zipfile normalizes backslashes on Windows during creation.
        path.write_bytes(path.read_bytes().replace(b"a/b", rb"a\b"))
    with pytest.raises(Problem) as e:
        detect(path, {})
    assert e.value.code == "unsafe"


def test_archive_links_limits_and_password(tmp_path, run_job):
    path = tmp_path / "file.zip"
    with zipfile.ZipFile(path, "w") as z:
        entry = zipfile.ZipInfo("shortcut")
        entry.external_attr = stat.S_IFLNK << 16
        z.writestr(entry, "other")
    with zipfile.ZipFile(path) as z:
        with pytest.raises(Problem) as e:
            check_zip(z)
        assert e.value.code == "unsafe"
        member = z.infolist()[0]
        member.external_attr = 0
        member.file_size = MAX_EXPANDED + 1
        with pytest.raises(Problem) as e:
            check_zip(z)
        assert e.value.code == "limit"
        member.flag_bits |= 1
        with pytest.raises(Problem) as e:
            check_zip(z)
        assert e.value.code == "encrypted"

    path = tmp_path / "file.tar"
    with tarfile.open(path, "w") as z:
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../x"
        z.addfile(link)
    with pytest.raises(Problem) as e:
        run_job(path, "archive:zip")
    assert e.value.code == "unsafe"

    import py7zr

    path = tmp_path / "file.7z"
    with py7zr.SevenZipFile(path, "w", password="example") as z:
        z.writestr(b"sealed", "notes.txt")
    with pytest.raises(Problem) as e:
        run_job(path, "archive:zip")
    assert e.value.code == "encrypted"


def test_expanded_stream_budget():
    with pytest.raises(Problem) as e:
        list(checked([("ok", MAX_EXPANDED, None), ("extra", 1, None)]))
    assert e.value.code == "limit"


@pytest.mark.parametrize("fmt", ["zip", "7z"])
def test_repacking_refuses_short_source(tmp_path, run_job, monkeypatch, fmt):
    import io

    from converter.engines import archive

    def truncated(_context):
        yield "notes.txt", 8, io.BytesIO(b"cut")

    monkeypatch.setattr(archive, "source_items", truncated)
    with pytest.raises(Problem, match="size changed"):
        run_job(source(tmp_path), "archive:" + fmt)
