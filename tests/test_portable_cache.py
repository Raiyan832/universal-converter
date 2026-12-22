"""Exercise the packaged Python cache using only generated source files."""

import importlib.util
import os
import shutil
import subprocess
import sys

import pytest

from scripts import portable_cache


@pytest.fixture()
def package(tmp_path):
    root = tmp_path / "packaged files"
    for file in (
        "converter/example.py",
        "runtime/Lib/stdlib.py",
        "runtime/Lib/site-packages/PIL/__init__.py",
        "runtime/Lib/site-packages/other/lib.py",
    ):
        source = root / file
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("value = 123\n", encoding="utf-8")
    return root


def test_cache_relocates_and_checks_content(package, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "external"))
    assert portable_cache.prepare(package) == 3
    assert not (tmp_path / "external").exists()
    moved = shutil.copytree(package, tmp_path / "moved Ω")
    mapping, files = portable_cache.inventory(moved)
    assert len(files) == 3
    assert not (moved / "runtime/Lib/site-packages/other/__pycache__").exists()
    for path in files:
        data = path.read_bytes()
        assert data[:4] == importlib.util.MAGIC_NUMBER
        assert int.from_bytes(data[4:8], "little") == 3
        assert data[8:16] == importlib.util.source_hash(mapping[path].read_bytes())
        assert mapping[path].relative_to(moved).as_posix().encode() in data
        assert str(tmp_path).encode() not in data
    assert portable_cache.verify(moved) == {"files": 3, "bytes": sum(p.stat().st_size for p in files)}

    def read_value():
        return subprocess.check_output(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import example; print(example.value)",
                str(moved / "converter"),
            ],
            text=True,
        ).strip()

    assert read_value() == "123"
    source = moved / "converter/example.py"
    before = source.stat()
    source.write_bytes(source.read_bytes().replace(b"123", b"999"))
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert read_value() == "999"
    with pytest.raises(ValueError, match="differs from source"):
        portable_cache.verify(moved)


@pytest.mark.parametrize("problem", ["missing", "extra", "altered"])
def test_cache_rejects_damage(package, problem):
    portable_cache.prepare(package)
    with pytest.raises(ValueError, match="Unexpected Python bytecode"):
        portable_cache.prepare(package)
    cached = next(package.rglob("*.pyc"))
    if problem == "missing":
        cached.unlink()
    elif problem == "extra":
        cached.with_name("unused.pyc").write_bytes(b"unknown")
    else:
        data = cached.read_bytes()
        # The header and its source hash are unchanged.
        cached.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(ValueError, match="bytecode|differs from source"):
        portable_cache.verify(package)
