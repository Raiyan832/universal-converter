"""Adapters contribute routes and matching typed options to both desktop and CLI."""

from __future__ import annotations

import os
from functools import lru_cache

from .domain import Field, Info, Problem, Route


@lru_cache
def adapters():
    from .engines import (
        archive,
        attachments,
        bitmap,
        books,
        captions,
        documents,
        images,
        lecture,
        media,
        music,
        ocr,
        pdf,
        speech,
        stills,
        tables,
        xps,
    )

    return (
        images,
        media,
        pdf,
        xps,
        tables,
        captions,
        bitmap,
        documents,
        books,
        speech,
        ocr,
        lecture,
        archive,
        music,
        attachments,
        stills,
    )


def routes(info: Info, tools: dict) -> list[Route]:
    return [r for adapter in adapters() for r in adapter.routes(info, tools)]


def match(info: Info, key: str, tools: dict):
    candidates = routes(info, tools)
    route = next((r for r in candidates if r.key == key), None)
    if not route:
        matches = [r for r in candidates if r.target == key]
        if len(matches) == 1:
            route = matches[0]
        elif matches:
            raise Problem(
                "Choose a specific operation: " + ", ".join(r.key for r in matches), "direction"
            )
    if not route:
        raise Problem(
            reason(info, tools)
            if not candidates
            else f"{key} is unavailable for {info.fmt.upper()}. Check the format list and Engines.",
            "direction",
        )
    if route.requires:
        raise Problem(route.requires, "dependency")
    return route


def reason(info, tools):
    if info.kind in ("slides", "iwork", "drawing") or info.fmt in {"doc", "ppt", "ott"}:
        return "Install LibreOffice for this document or supply a modern Office file."
    if info.kind in {"video", "audio", "codec-image"} and not tools.get("ffmpeg"):
        return "FFmpeg and FFprobe are required for this file."
    return f"{info.fmt.upper()} is recognized but has no available conversion route."


def adapter_for(route):
    return next(a for a in adapters() if route.engine in a.ENGINES)


def fields(info, route, tools):
    from .engines import media

    result = list(adapter_for(route).fields(info, route, tools))
    if (
        route.suffix != "pcm"
        and (route.suffix in media.AUDIO or route.suffix in media.VIDEO)
        and tools.get("ffmpeg")
        and tools.get("ffprobe")
    ):
        result.append(
            Field(
                "full_decode",
                "Decode the entire output to check for errors",
                False,
                section="Integrity",
                hint="Short media are checked in full. Long or unknown durations normally use a three-second sample. A full check takes longer.",
            )
        )
    if len({f.key for f in result}) != len(result):
        raise RuntimeError(f"Duplicate option in {route.key}")
    return result


def settings(info, route, tools, supplied: dict):
    specs = fields(info, route, tools)
    allowed = {f.key for f in specs} | {"threads"}
    if extra := supplied.keys() - allowed:
        raise Problem("Unknown or inapplicable setting: " + ", ".join(sorted(extra)), "settings")
    specs.append(Field("threads", "CPU threads", min(os.cpu_count() or 1, 4), bounds=(1, 128)))
    return {f.key: f.validate(supplied.get(f.key, f.default)) for f in specs}


def common_routes(files: list[Info], tools: dict) -> list[Route]:
    if not files:
        return []
    result = routes(files[0], tools)
    seen = {signature(files[0])}
    for info in files[1:]:
        sig = signature(info)
        if sig not in seen:
            allowed = {r.key for r in routes(info, tools)}
            result = [r for r in result if r.key in allowed]
            seen.add(sig)
    return result


def signature(info: Info):
    return (
        info.kind,
        info.fmt,
        tuple((s["type"], s["codec"]) for s in info.details.get("streams", [])),
        bool(info.details.get("excerpt")),
        info.details.get("frames", 1) > 1,
        bool(info.details.get("attachments")),
        bool(info.details.get("macros")),
        info.details.get("precision"),
        bool(info.details.get("exif")),
        info.details.get("container"),
    )


def combined_routes(files: list[Info], tools: dict) -> list[Route]:
    if len(files) < 2:
        return []
    from .engines import archive, images, media, pdf

    return [r for a in (images, media, pdf, archive) for r in a.combine(files, tools)]
