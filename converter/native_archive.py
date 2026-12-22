"""Read selected native formats as byte streams. No native extraction or external filters."""

from __future__ import annotations

import ctypes as ct
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from .domain import Problem
from .resources import ASSETS, ROOT
from .safety import MAX_EXPANDED, MAX_MEMBERS, member_name

DIRECTORY = ROOT / "tools" / "libarchive"
FORMATS = {
    "rar": ("rar", "rar5"),
    "cbr": ("rar", "rar5"),
    "cab": ("cab",),
    "cpio": ("cpio",),
    "ar": ("ar",),
    "iso": ("iso9660",),
    "lzh": ("lha",),
    "xar": ("xar",),
}
EXPECTED = 3008011
FILE, DIRECTORY_ENTRY = 0o100000, 0o040000
MISSING = "This archive requires the private libarchive reader. Restore it from the Windows bundle."


def signature(head):
    if head.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if head.startswith(b"MSCF\0\0\0\0"):
        return "cab"
    if head.startswith(b"!<arch>\n"):
        return "ar"
    if head[32769:32774] == b"CD001":
        return "iso"
    if head.startswith((b"070701", b"070702", b"070707")) and re.fullmatch(
        rb"[a-fA-F0-9]{20}", head[6:26]
    ):
        return "cpio"
    if re.fullmatch(rb"-l[h]([0-7]|d)-|-lz[45s]-", head[2:7]):
        return "lzh"
    if head.startswith(b"xar!\0\x1c"):
        return "xar"
    return ""


@lru_cache(maxsize=1)
def library():
    if os.name != "nt":
        raise Problem(MISSING, "dependency")
    path = DIRECTORY / "archive.dll"
    try:
        record = json.loads((ASSETS / "archive.json").read_text("utf-8"))
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != record["archive.dll"]:
                raise Problem("The archive library failed its local integrity check.", "dependency")
        # Resolve dependencies only from the application library directory and System32.
        dll = ct.CDLL(str(path), winmode=0x00000100 | 0x00000800)
        ptr, number, wide = ct.c_void_p, ct.c_int, ct.c_wchar_p

        def bind(name, result, *args):
            fn = getattr(dll, "archive_" + name)
            fn.restype = result
            fn.argtypes = list(args)

        bind("version_number", number)
        if dll.archive_version_number() != EXPECTED:
            raise Problem("Unsupported private libarchive version.", "dependency")
        bind("read_new", ptr)
        bind("read_free", number, ptr)
        bind("read_support_filter_none", number, ptr)
        for fmt in sorted({k for names in FORMATS.values() for k in names}):
            bind("read_support_format_" + fmt, number, ptr)
        bind("read_open_filename_w", number, ptr, wide, ct.c_size_t)
        bind("read_next_header", number, ptr, ct.POINTER(ptr))
        bind("read_data", ct.c_ssize_t, ptr, ptr, ct.c_size_t)
        bind("read_data_skip", number, ptr)
        bind("read_has_encrypted_entries", number, ptr)
        bind("entry_filetype", ct.c_uint, ptr)
        bind("entry_size", ct.c_int64, ptr)
        bind("entry_size_is_set", number, ptr)
        bind("entry_is_encrypted", number, ptr)
        bind("entry_sparse_count", number, ptr)
        bind("entry_pathname_w", wide, ptr)
        bind("entry_symlink_w", wide, ptr)
        bind("entry_hardlink_w", wide, ptr)
        bind("error_string", ct.c_char_p, ptr)
        return dll
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        raise Problem(MISSING, "dependency", str(exc)) from exc


def status():
    try:
        library()
    except Problem:
        return ""
    return "3.8.11"


def check(code, handle):
    if code < 0:
        detail = (library().archive_error_string(handle) or b"").decode("utf-8", "replace")[:500]
        if "encrypt" in detail.lower() or "passphrase" in detail.lower():
            raise Problem("The archive contains encrypted entries.", "encrypted")
        if "unsupported" in detail.lower() or "not supported" in detail.lower():
            raise Problem("This archive uses an unsupported compression feature.", "feature", detail)
        raise Problem("Archive is damaged or unreadable.", "corrupt", detail)
    return code


@contextmanager
def opened(path, fmt):
    dll = library()
    handle = dll.archive_read_new()
    if not handle:
        raise Problem("Cannot allocate an archive reader.", "limit")
    try:
        check(dll.archive_read_support_filter_none(handle), handle)
        for name in FORMATS[fmt]:
            check(getattr(dll, "archive_read_support_format_" + name)(handle), handle)
        check(dll.archive_read_open_filename_w(handle, str(path), 1024 * 64), handle)
        yield dll, handle
    finally:
        dll.archive_read_free(handle)


class EntryStream(io.RawIOBase):
    def __init__(self, dll, handle, size):
        self.dll = dll
        self.handle = handle
        self.remaining = size

    def readable(self):
        return True

    def readinto(self, target):
        if not target:
            return 0
        count = min(self.remaining + 1, len(target), 1 << 20)
        data = (ct.c_char * count).from_buffer(target)
        read = check(self.dll.archive_read_data(self.handle, data, count), self.handle)
        self.remaining -= read
        if self.remaining < 0 or (not read and self.remaining):
            raise Problem("An archive member differs from its recorded size.", "corrupt")
        return read


def items(path, fmt, *, contents=True):
    seen = set()
    expanded = 0
    with opened(path, fmt) as (lib, handle):
        entry = ct.c_void_p()
        count = 0
        while True:
            status_code = check(lib.archive_read_next_header(handle, ct.byref(entry)), handle)
            if status_code == 1:  # ARCHIVE_EOF
                break
            if status_code or not entry:
                raise Problem("Invalid archive directory entry.", "corrupt")
            count += 1
            if count > MAX_MEMBERS:
                raise Problem("The archive has too many entries.", "limit")
            if (
                lib.archive_entry_is_encrypted(entry)
                or lib.archive_read_has_encrypted_entries(handle) == 1
            ):
                raise Problem("Encrypted archive members are unsupported.", "encrypted")
            filetype = lib.archive_entry_filetype(entry)
            if (
                filetype not in (FILE, DIRECTORY_ENTRY)
                or lib.archive_entry_hardlink_w(entry) is not None
                or lib.archive_entry_symlink_w(entry) is not None
                or lib.archive_entry_sparse_count(entry)
            ):
                raise Problem("Archive links, devices and sparse entries are disabled.", "unsafe")
            try:
                name = lib.archive_entry_pathname_w(entry)
            except UnicodeError as exc:
                raise Problem("Cannot decode an archive member name.", "encoding") from exc
            if not name:
                raise Problem("Missing or undecodable archive member name.", "encoding")
            if filetype == DIRECTORY_ENTRY and name in (".", "./"):
                check(lib.archive_read_data_skip(handle), handle)
                continue
            while name.startswith("./"):
                name = name[2:]
            name = member_name(name)
            if name.casefold() in seen:
                raise Problem("Duplicate archive member names.", "unsafe")
            seen.add(name.casefold())
            if filetype == DIRECTORY_ENTRY:
                check(lib.archive_read_data_skip(handle), handle)
                continue
            size = lib.archive_entry_size(entry)
            if not lib.archive_entry_size_is_set(entry) or size < 0:
                raise Problem(
                    "A member has no known size. Use an archive with recorded lengths.", "feature"
                )
            expanded += size
            if expanded > MAX_EXPANDED:
                raise Problem("Expanded archive exceeds the safety budget.", "limit")
            if contents:
                with io.BufferedReader(EntryStream(lib, handle, size), 65536) as data:
                    yield name, size, data
                    if data.read(1):
                        raise Problem("Conversion left an archive entry incomplete.", "corrupt")
            else:
                yield name, size, None
                check(lib.archive_read_data_skip(handle), handle)
        if lib.archive_read_has_encrypted_entries(handle) == 1:
            raise Problem("The archive contains encrypted entries.", "encrypted")


def inspect(path, fmt, raster):
    count, pictures, expanded = 0, 0, 0
    for name, size, _ in items(path, fmt, contents=False):
        count += 1
        expanded += size
        if name.rsplit(".", 1)[-1].lower() in raster:
            pictures += 1
    details = dict(entries=count, expanded=expanded)
    if fmt == "rar" and pictures and (path.suffix.lower() == ".cbr" or count == pictures):
        return "comic", "cbr", {**details, "pages": pictures}
    return "archive", fmt, details


def comic_pages(info, selection):
    """Native archives are sequential. Stage selected pages under generated numeric names."""
    from .detect import RASTER
    from .domain import page_indices
    from .engines.images import comic_image, natural_key

    names = sorted(
        (
            n
            for n, _, _ in items(info.file, "cbr", contents=False)
            if n.rsplit(".", 1)[-1].lower() in RASTER
        ),
        key=natural_key,
    )
    indices = page_indices(selection, len(names))
    selected = [names[i] for i in indices]
    if not selected:
        raise Problem("No comic pages were found.", "empty")
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="comic-") as temp:
        files = {name: Path(temp) / f"p{index}.bin" for index, name in enumerate(selected)}
        for name, size, src in items(info.file, "cbr"):
            if name in files:
                if size > 128 << 20:
                    raise Problem("Comic book image exceeds the per-page size limit.", "limit")
                if shutil.disk_usage(temp).free < size + (32 << 20):
                    raise Problem("Not enough free space for temporary comic pages.", "disk")
                with files[name].open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
            else:
                while src.read(1 << 20):
                    pass
        for index, file in zip(indices, files.values(), strict=True):
            yield comic_image(file, index + 1)
