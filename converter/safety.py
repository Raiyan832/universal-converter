"""Input budgets and destination policies shared by individual adapters."""

from __future__ import annotations

import os
import re
import shutil
import stat
import zipfile
from pathlib import Path, PureWindowsPath

from .domain import Problem

MAX_MEMBERS = 25000
MAX_EXPANDED = 4 * 1024**3
MAX_PART = 512 * 1024**2
MAX_PIXELS = 110_000_000
MAX_TEXT = 128 * 1024**2
MAX_FRAMES = 20000
BAD_NAMES = re.compile(r"[\x00-\x1f<>:\"/\\|?*]|[\u202a-\u202e\u2066-\u2069]")


def local_file(path) -> Path:
    raw = os.fspath(path)
    if os.name == "nt" and (raw.startswith(("\\\\", "//")) or ":" in raw[2:]):
        raise Problem("Use a local file, without network paths or alternate data streams.", "path")
    file = Path(path).resolve(strict=True)
    if os.name == "nt" and str(file).startswith("\\\\"):
        raise Problem("Copy this file to a local drive first.", "path")
    if not file.is_file():
        raise Problem("Select a regular file.", "invalid")
    return file


def check_size(file: Path, limit=MAX_TEXT):
    if file.stat().st_size > limit:
        raise Problem(
            f"This operation needs the full file in memory. Split it into pieces below "
            f"{limit // 2**20} MB or choose a streaming route.",
            "limit",
        )


def check_pixels(w, h):
    if w <= 0 or h <= 0 or w * h > MAX_PIXELS or max(w, h) > 100000:
        raise Problem("Invalid or excessively large image dimensions. Reduce the resolution.", "limit")


def member_name(raw: str) -> str:
    if not raw or raw.startswith(("\\", "/")) or "\\" in raw or PureWindowsPath(raw).drive:
        raise Problem("Unsafe absolute or ambiguous archive path.", "unsafe")
    parts = raw.rstrip("/").split("/")
    for part in parts:
        if (
            part in ("", ".", "..")
            or BAD_NAMES.search(part)
            or part.endswith((" ", "."))
            or PureWindowsPath(part).is_reserved()
            or len(part) > 255
        ):
            raise Problem("Unsafe or reserved archive entry name.", "unsafe")
    return "/".join(parts)


def check_zip(z: zipfile.ZipFile, *, package=False) -> list[zipfile.ZipInfo]:
    items = z.infolist()
    if len(items) > MAX_MEMBERS:
        raise Problem("Too many entries in this archive.", "limit")
    names = set()
    expanded = 0
    for item in items:
        if item.flag_bits & 1:
            raise Problem("This archive is encrypted. Supply a decrypted copy.", "encrypted")
        name = member_name(item.orig_filename)
        if name.casefold() in names:
            raise Problem("Duplicate archive names could overwrite one another.", "unsafe")
        names.add(name.casefold())
        if stat.S_ISLNK(item.external_attr >> 16):
            raise Problem("Archive links are disabled.", "unsafe")
        expanded += item.file_size
        if (
            expanded > MAX_EXPANDED
            or (package and item.file_size > MAX_PART)
            or item.file_size > max(32 << 20, item.compress_size * 1000)
        ):
            raise Problem("Archive expansion exceeds the safety budget.", "limit")
    return items


def part_bytes(z: zipfile.ZipFile, name: str, limit=32 << 20) -> bytes:
    if z.getinfo(name).file_size > limit:
        raise Problem("Document part exceeds the safety budget.", "limit")
    return z.read(name)


def output_stem(name: str, fallback: str) -> str:
    if name and (
        BAD_NAMES.search(name) or name.strip(" .") != name or PureWindowsPath(name).is_reserved()
    ):
        raise Problem("Choose an output name without reserved characters or path separators.", "path")
    stem = name or BAD_NAMES.sub("_", fallback).strip(" .")
    if not stem or PureWindowsPath(stem).is_reserved():
        stem = "Converted"
    while len(stem.encode("utf-16le")) > 414:
        stem = stem[:-1]
    return stem


def output_dir(directory: str, src: Path) -> Path:
    if directory.startswith(("//", "\\\\")):
        raise Problem("Choose a local output folder.", "path")
    out = (Path(directory) if directory else src.parent / "Converted").resolve()
    if str(out).startswith("\\\\"):
        raise Problem("Choose a local output folder.", "path")
    out.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(out).free < 32 << 20:
        raise Problem("Less than 32 MB of free space in this destination.", "disk")
    return out


def publish(temp: Path, directory: Path, stem: str, ext: str) -> Path:
    """Atomic publication with no replace, even across concurrent jobs."""
    if not re.fullmatch(r"[a-z0-9]+(?:\.[a-z0-9]+)*", ext):
        raise Problem("Invalid destination type.", "path")
    for i in range(1, 100001):
        name = stem if i == 1 else f"{stem} ({i})"
        target = directory / f"{name}.{ext}"
        try:
            if os.name == "nt":
                # Windows rename fails with ERROR_ALREADY_EXISTS, never replaces.
                os.rename(temp, target)
            else:
                os.link(temp, target)
                temp.unlink()
            return target
        except FileExistsError:
            continue
    raise Problem("Too many files share that name. Choose a different output name.", "path")
