"""Repackage ordinary files without ever extracting an archive path to disk."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import json
import lzma
import shutil
import tarfile
import zipfile
from contextlib import contextmanager

from .. import native_archive
from ..domain import Field, Problem, Route
from ..safety import MAX_EXPANDED, MAX_MEMBERS, check_zip, member_name

ENGINES = {"archive", "pack", "manifest"}
FORMATS = {
    "zip": "ZIP",
    "7z": "7-Zip",
    "tar": "TAR",
    "tar.gz": "Gzip TAR",
    "tar.bz2": "Bzip2 TAR",
    "tar.xz": "XZ TAR",
    "tar.zst": "Zstandard TAR",
}
COMPRESSED = {"gz", "bz2", "xz", "zst"}


def routes(info, tools):
    if info.kind not in {"archive", "comic"}:
        return
    need = (
        native_archive.MISSING
        if info.fmt in native_archive.FORMATS and not tools.get("libarchive")
        else ""
    )
    for ext, label in FORMATS.items():
        yield Route(
            "archive",
            ext,
            label,
            "Archive",
            "Repackages regular files only. Empty folders, permissions and timestamps may be lost.",
            requires=need,
        )
    yield Route(
        "manifest",
        "json",
        "File inventory and SHA-256",
        "Archive",
        "Reads each file and computes its checksum.",
        requires=need,
    )


def combine(files, tools):
    for ext, label in FORMATS.items():
        yield Route(
            "pack",
            ext,
            f"Pack as {label}",
            "Combine",
            "Stores original files. Duplicate names are numbered.",
        )


def fields(info, route, tools):
    if route.target == "zip":
        yield Field("level", "Compression level", 6, bounds=(0, 9), hint="0 stores uncompressed data")


def checked(items):
    seen = set()
    total = 0
    for name, size, source in items:
        while name.startswith("./"):
            name = name[2:]
        name = member_name(name)
        if name.casefold() in seen:
            raise Problem("Archive contains conflicting file names.", "unsafe")
        if len(seen) >= MAX_MEMBERS or size < 0 or size + total > MAX_EXPANDED:
            raise Problem("Archive exceeds the entry count or expanded size budget.", "limit")
        seen.add(name.casefold())
        total += size
        yield name, size, source
    if not seen:
        raise Problem("This archive does not contain any ordinary files.", "empty")


def tar_items(path):
    with tarfile.open(path, "r|") as tar:
        for item in tar:
            if item.isdir():
                continue
            if not item.isfile() or item.issparse():
                raise Problem("Links, devices and sparse TAR entries are disabled.", "unsafe")
            with tar.extractfile(item) as stream:
                yield item.name, item.size, stream


def unpack_stream(c):
    src = c.src
    dst = c.work / "stream.bin"
    with src.open("rb") as infile, dst.open("xb") as out:
        if c.info.fmt == "zst":
            import zstandard

            # The pinned C backend takes bytes. Its streaming encoder uses
            # a 2 MiB window even for a tiny TAR. Bound both window and output.
            reader = zstandard.ZstdDecompressor(max_window_size=128 << 20).stream_reader(infile)
        elif c.info.fmt == "xz":
            # Native LZMA decoder with bounded dictionary memory.
            decoder = lzma.LZMADecompressor(memlimit=256 << 20)
            while not decoder.eof:
                buf = infile.read(512 * 1024) if decoder.needs_input else b""
                if not buf and decoder.needs_input:
                    raise Problem("Truncated XZ stream.", "corrupt")
                chunk = decoder.decompress(buf, max_length=1 << 20)
                if out.tell() + len(chunk) > MAX_EXPANDED:
                    raise Problem("Compressed stream exceeds safety budget.", "limit")
                out.write(chunk)
            if decoder.unused_data or infile.read(1):
                raise Problem("Multiple XZ streams are unsupported.", "feature")
            return dst
        else:
            reader = (gzip.open if c.info.fmt == "gz" else bz2.open)(infile, "rb")
        with reader:
            while chunk := reader.read(1 << 20):
                if out.tell() + len(chunk) > MAX_EXPANDED:
                    raise Problem("Compressed stream exceeds safety budget.", "limit")
                out.write(chunk)
    return dst


def seven_items(c):
    import py7zr
    from py7zr.io import WriterFactory

    class Spool(WriterFactory):
        def __init__(self):
            self.files = {}
            self.total = 0

        def create(self, filename):
            # The callback receives a normalized path, never use it as a destination.
            file = c.work / f"member-{len(self.files)}.bin"
            handle = file.open("x+b")
            self.files[filename] = file, handle
            factory = self

            class LimitedFile:
                def write(self, data):
                    factory.total += len(data)
                    if factory.total > MAX_EXPANDED:
                        raise Problem("7z output exceeded the size limit.", "limit")
                    return handle.write(data)

                def read(self, size=None):
                    return handle.read(-1 if size is None else size)

                def size(self):
                    return handle.tell()

                def seek(self, offset, whence=0):
                    return handle.seek(offset, whence)

                def flush(self):
                    return handle.flush()

                def close(self):
                    handle.close()

            return LimitedFile()

    spool = Spool()
    try:
        with py7zr.SevenZipFile(c.src, "r", max_extract_size=MAX_EXPANDED) as z:
            if z.needs_password():
                raise Problem("This 7-Zip file is encrypted.", "encrypted")
            items = z.list()
            if len(items) > MAX_MEMBERS or sum(it.uncompressed or 0 for it in items) > MAX_EXPANDED:
                raise Problem("7z package exceeds the safety budget.", "limit")
            names = []
            for it in items:
                member_name(it.filename)
                if it.is_symlink or not (it.is_file or it.is_directory):
                    raise Problem("7z links and special entries are disabled.", "unsafe")
                if it.is_file:
                    names.append(it.filename)
            if len(set(n.casefold() for n in names)) != len(names):
                raise Problem("Duplicate archive member.", "unsafe")
            z.extract(targets=names, factory=spool)
        if len(names) != len(spool.files):
            raise Problem("Could not extract all 7z files safely.", "corrupt")
        for name, (file, handle) in spool.files.items():
            handle.close()
            with file.open("rb") as f:
                yield name.replace("\\", "/"), file.stat().st_size, f
    finally:
        for file, handle in spool.files.values():
            handle.close()
            file.unlink(missing_ok=True)


def source_items(c):
    if c.route.engine == "pack":
        names = set()
        for info in c.files:
            file = info.file
            name = file.name
            n = 1
            while name.casefold() in names:
                n += 1
                name = f"{file.stem} ({n}){file.suffix}"
            names.add(name.casefold())
            with file.open("rb") as f:
                yield member_name(name), info.size, f
    elif c.info.fmt in ("zip", "cbz"):
        with zipfile.ZipFile(c.src) as z:
            for entry in check_zip(z):
                if not entry.is_dir():
                    with z.open(entry) as stream:
                        yield entry.filename, entry.file_size, stream
    elif c.info.fmt == "7z":
        yield from seven_items(c)
    elif c.info.fmt in native_archive.FORMATS:
        yield from native_archive.items(c.src, c.info.fmt)
    elif c.info.fmt == "tar":
        yield from tar_items(c.src)
    else:
        unpacked = unpack_stream(c)
        if tarfile.is_tarfile(unpacked):
            yield from tar_items(unpacked)
        else:
            with unpacked.open("rb") as stream:
                yield c.src.stem, unpacked.stat().st_size, stream


@contextmanager
def tar_output(c):
    if c.target == "tar.zst":
        import zstandard

        with c.output.open("xb") as f, zstandard.ZstdCompressor().stream_writer(f) as stream:
            with tarfile.open(mode="w|", fileobj=stream) as z:
                yield z
    else:
        mode = "w|" + (c.target.split(".")[-1] if "." in c.target else "")
        with tarfile.open(str(c.output), mode) as z:
            yield z


def execute(c):
    def records():
        iterator = source_items(c)
        if c.route.engine != "pack":
            iterator = checked(iterator)
        count = 0
        for count, item in enumerate(iterator, 1):
            c.report(
                min(0.95, count / max(1, c.info.details.get("entries", len(c.files)))),
                f"Reading file {count}",
            )
            yield item
        c.metrics["entries"] = count

    if c.route.engine == "manifest":
        manifest = []
        for name, size, source in records():
            manifest.append(
                dict(path=name, bytes=size, sha256=hashlib.file_digest(source, "sha256").hexdigest())
            )
        c.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    elif c.target == "zip":
        level = c.settings["level"]
        with zipfile.ZipFile(
            c.output, "w", zipfile.ZIP_DEFLATED if level else 0, compresslevel=level or None
        ) as z:
            for name, size, source in records():
                with z.open(name, "w", force_zip64=size >= (1 << 31)) as out:
                    written = 0
                    while block := source.read(1 << 20):
                        written += out.write(block)
                    if written != size:
                        raise Problem("A member's size changed while reading.", "corrupt")
    elif c.target == "7z":
        import py7zr

        with py7zr.SevenZipFile(c.output, "w") as z:
            for i, (name, size, source) in enumerate(records()):
                temp = c.work / f"temp-{i}.bin"
                with temp.open("xb") as out:
                    shutil.copyfileobj(source, out, 1 << 20)
                if temp.stat().st_size != size:
                    raise Problem("A member's size changed while reading.", "corrupt")
                z.write(temp, name)
                temp.unlink()
    else:
        with tar_output(c) as z:
            for name, size, source in records():
                entry = tarfile.TarInfo(name)
                entry.size = size
                entry.mode = 0o644
                z.addfile(entry, source)
