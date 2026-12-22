"""Serializable values shared by the desktop app, CLI and isolated workers."""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

Progress = Callable[[float, str], None]


class Problem(Exception):
    """A recoverable per-job error with a stable category and actionable message."""

    def __init__(self, message: str, code: str = "conversion", detail: str = ""):
        super().__init__(message)
        self.code = code
        self.detail = detail[-4096:]


class Cancelled(Problem):
    def __init__(self):
        super().__init__("Cancelled. No output was published.", "cancelled")


def quiet(fraction: float, message: str) -> None:
    pass


def phase(report: Progress, start: float, end: float) -> Progress:
    return lambda fraction, message: report(start + (end - start) * max(0, min(1, fraction)), message)


def size_label(n: int | float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return ""


def clock_label(seconds: float, precise: bool = False) -> str:
    ms = max(0, round(seconds * 1000))
    h, rest = divmod(ms, 3600000)
    m, rest = divmod(rest, 60000)
    s, rem = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}" + (f".{rem:03d}" if precise else "")


def page_indices(expression: str, total: int) -> list[int]:
    """1-based inclusive page ranges. Preserve order and remove duplicates."""
    if not expression.strip():
        return list(range(total))
    selected: dict[int, None] = {}
    for pair in expression.split(","):
        match = re.fullmatch(r"\s*(\d{1,7})(?:\s*-\s*(\d{1,7}))?\s*", pair)
        if not match:
            raise Problem("Enter pages like 1, 3-5 or leave the field blank for all pages.", "settings")
        a, b = int(match[1]), int(match[2] or match[1])
        if not (1 <= a <= b <= total):
            raise Problem(f"The page range must be within 1–{total}.", "settings")
        for index in range(a - 1, b):
            selected[index] = None
    return list(selected)


@dataclass
class Info:
    path: str
    kind: str
    fmt: str
    size: int
    mtime: int
    details: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    evidence: str = ""
    preview: str = ""

    @property
    def file(self) -> Path:
        return Path(self.path)

    @property
    def summary(self) -> str:
        d = self.details
        if self.fmt == "vobsub" and "companion" in d:
            total = self.size + d["companion"][0]
            tracks = len(self.streams("subtitle"))
            return f"VobSub pair  ·  {size_label(total)}  ·  {tracks} track" + (
                "s" if tracks != 1 else ""
            )
        parts = [self.fmt.upper(), size_label(self.size)]
        if d.get("width"):
            parts.append(f"{d['width']} × {d['height']}")
        if d.get("duration"):
            parts.append(clock_label(d["duration"]))
        if d.get("pages"):
            parts.append(f"{d['pages']} page" + ("s" if d["pages"] != 1 else ""))
        if d.get("frames", 0) > 1:
            parts.append(f"{d['frames']} frames")
        if d.get("attachments"):
            parts.append(f"{d['attachments']} attachment" + ("s" if d["attachments"] != 1 else ""))
        if d.get("encoding"):
            parts.append(d["encoding"])
        return "  ·  ".join(parts)

    def streams(self, kind: str) -> list[dict]:
        return [s for s in self.details.get("streams", []) if s["type"] == kind]

    def check(self) -> None:
        stat = self.file.stat()
        if (self.size, self.mtime) != (stat.st_size, stat.st_mtime_ns):
            raise Problem("The input changed after import. Remove it and add it again.", "changed")
        if self.fmt == "vobsub" and self.kind == "bitmap-subtitle":
            from .engines.subpictures import check_pair

            check_pair(self)


@dataclass(frozen=True)
class Route:
    engine: str
    target: str
    label: str
    group: str
    note: str = ""
    extension: str = ""
    requires: str = ""

    @property
    def key(self) -> str:
        return self.engine + ":" + self.target

    @property
    def suffix(self) -> str:
        return self.extension or self.target


@dataclass
class Request:
    files: list[Info]
    route: str
    directory: str = ""
    stem: str = ""
    options: dict = field(default_factory=dict)

    @classmethod
    def load(cls, value: dict) -> Request:
        return cls(**{**value, "files": [Info(**f) for f in value["files"]]})

    def dump(self) -> dict:
        return asdict(self)


@dataclass
class Result:
    path: str
    size: int
    seconds: float
    warnings: list[str] = field(default_factory=list)
    verification: dict = field(default_factory=dict)
    engine: str = ""


@dataclass
class Context:
    files: list[Info]
    route: Route
    settings: dict
    tools: dict
    work: Path
    output: Path
    report: Progress = quiet
    warnings: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    @property
    def info(self) -> Info:
        return self.files[0]

    @property
    def src(self) -> Path:
        return self.info.file

    @property
    def target(self) -> str:
        return self.route.target

    @property
    def threads(self) -> int:
        return self.settings.get("threads", min(4, os.cpu_count() or 1))

    def warn(self, message: str) -> None:
        if message and message not in self.warnings:
            self.warnings.append(message)

    def tool(self, name: str) -> str:
        path = self.tools.get(name)
        if not path or not Path(path).is_file():
            raise Problem(f"{name} is unavailable. Check Engines and refresh.", "dependency")
        return path


@dataclass
class Field:
    key: str
    label: str
    default: Any
    choices: list[tuple[Any, str]] | None = None
    bounds: tuple[float, float] | None = None
    hint: str = ""
    section: str = "General"

    def validate(self, value):
        if self.choices is not None:
            if any(type(value) is type(v) and value == v for v, _ in self.choices):
                return value
        elif type(value) is type(self.default) or (
            isinstance(self.default, float) and type(value) is int
        ):
            if self.bounds is not None:
                if self.bounds[0] <= value <= self.bounds[1] and math.isfinite(value):
                    return type(self.default)(value)
            elif not isinstance(value, str) or ("\0" not in value and len(value) <= 8192):
                return value
        raise Problem(f"Invalid setting for {self.label}. {self.hint}".strip(), "settings")
