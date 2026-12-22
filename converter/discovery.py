"""Probe executable capabilities, including live encoding trials."""

from __future__ import annotations

import importlib.util
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .domain import Problem
from .process import run
from .resources import available_models, executable


def _list(program, *args):
    return run([program, *args], timeout=15).decode("utf-8", "replace").strip()


def voices() -> list[dict]:
    if os.name == "nt":
        try:
            from winrt.windows.media.speechsynthesis import SpeechSynthesizer

            return [
                {"id": v.id, "name": v.display_name, "language": v.language}
                for v in SpeechSynthesizer.all_voices
            ]
        except (OSError, RuntimeError, ImportError):
            pass
    return []


def trial(ffmpeg: str, name: str) -> bool:
    try:
        run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=size=256x256:rate=1",
                "-frames:v",
                "1",
                "-c:v",
                name,
                "-f",
                "null",
                "-",
            ],
            timeout=12,
        )
        return True
    except (Problem, OSError):
        return False


def _media(ffmpeg: str, hardware: bool) -> dict:
    def extract(flag, pattern):
        return sorted(set(re.findall(pattern, _list(ffmpeg, "-hide_banner", flag), re.M)) - {"="})

    encoders = extract("-encoders", r"^\s*[VAS]\S{5}\s+(\S+)")
    decoders = extract("-decoders", r"^\s*[VAS]\S{5}\s+(\S+)")
    muxers = extract("-muxers", r"^\s*E\s+([\w,]+)")
    demuxers = extract("-demuxers", r"^\s*D\s+([\w,]+)")
    filters = extract("-filters", r"^\s*[A-Z.]{2,4}\s+(\w+)\s+")
    accelerators = extract("-hwaccels", r"^([a-z][a-z0-9_]+)\s*$")
    # Never allow playlist, device, script, pattern or external-resource demuxers.
    excluded = set(
        "avisynth vapoursynth concat dash hls applehttp live_flv sdp rtsp sap rtp "
        "webm_dash_manifest image2 image2pipe svg_pipe tty dvdvideo libcdio bin text "
        "ffmetadata ffconcat libgme libbluray cdxl data vobsub".split()
    )
    safe = [d for d in demuxers if not set(d.split(",")) & excluded]
    hardware_encoders = []
    if hardware:
        possible = [
            enc for enc in encoders if re.fullmatch(r"(h264|hevc|av1)_(nvenc|qsv|amf|videotoolbox)", enc)
        ]
        with ThreadPoolExecutor(3) as pool:
            hardware_encoders = [
                e
                for e, ok in zip(possible, pool.map(lambda x: trial(ffmpeg, x), possible), strict=True)
                if ok
            ]
    return dict(
        encoders=encoders,
        decoders=decoders,
        muxers=muxers,
        demuxers=safe,
        hardware=hardware_encoders,
        filters=filters,
        accelerators=accelerators,
        ffversion=_list(ffmpeg, "-version").splitlines()[0].split(" Copyright")[0],
    )


def discover(hardware=True) -> dict:
    from .native_archive import status
    from .neural import installed
    from .neural import voices as neural_voices

    tools = {n: executable(n) for n in ("ffprobe", "ffmpeg", "pandoc", "soffice", "fluidsynth", "piper")}
    tools["libarchive"] = status()
    tools["bitmap_subtitles"] = []
    try:
        import av

        tools["bitmap_subtitles"] = [
            codec
            for codec in ("pgssub", "dvdsub")
            if codec in av.codecs_available and av.Codec(codec, "r").type == "subtitle"
        ]
    except (ImportError, OSError, ValueError):
        pass
    tools.update(
        models=available_models(),
        voices=voices(),
        hardware=[],
        encoders=[],
        decoders=[],
        filters=[],
        accelerators=[],
        demuxers=[],
        muxers=[],
        readers=[],
        writers=[],
        issues=[],
        image_in=[],
        image_out=[],
    )
    tools["models"]["neural"] = installed() if importlib.util.find_spec("sherpa_onnx") else {}
    if "kokoro" in tools["models"]["neural"]:
        tools["voices"].extend(neural_voices())
    for name in ("tesserocr", "faster_whisper", "pypdfium2", "rawpy", "resvg_py", "pyarrow", "fontTools"):
        tools[name] = bool(importlib.util.find_spec(name))
    try:
        from PIL import Image

        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except (OSError, ImportError):
            pass
        Image.init()
        tools.update(image_in=sorted(Image.OPEN), image_out=sorted(Image.SAVE))
    except (ImportError, OSError) as exc:
        tools["issues"].append(str(exc))
    if tools["ffmpeg"] and tools["ffprobe"]:
        try:
            tools.update(_media(tools["ffmpeg"], hardware))
            _list(tools["ffprobe"], "-version")
        except (OSError, Problem) as exc:
            tools["issues"].append(f"FFmpeg: {exc}")
            tools["ffprobe"] = tools["ffmpeg"] = ""
    else:
        tools["ffprobe"] = tools["ffmpeg"] = ""
    if tools["pandoc"]:
        try:
            exe = tools["pandoc"]
            tools.update(
                readers=_list(exe, "--list-input-formats").splitlines(),
                writers=_list(exe, "--list-output-formats").splitlines(),
                pandoc_version=_list(exe, "--version").splitlines()[0],
            )
            if "--sandbox" not in _list(exe, "--help"):
                raise Problem("This version lacks a reader sandbox.")
        except (OSError, Problem) as exc:
            tools["issues"].append(f"Pandoc: {exc}")
            tools["pandoc"] = ""
    return tools


def tracker_args(container, song=0):
    if container == "libopenmpt":
        return ["-f", "libopenmpt", "-subsong", str(song - 1)]
    return []


def still_demuxer(head):
    """Identify single frames even when braces or percent signs resemble a file pattern."""
    if head.startswith(b"\x89PNG\r\n\x1a\n") and b"acTL" not in head:
        return "png_pipe"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff_pipe"
    if head.startswith((b"\xff\x0a", b"\0\0\0\x0cJXL \r\n\x87\n")):
        return "jpegxl_pipe"
    if head.startswith(b"\xff\xd8\xff\xf7"):
        return "jpegls_pipe"
    if head.startswith(b"v/1\x01"):
        return "exr_pipe"
    if head.startswith((b"#?RADIANCE", b"#?RGBE")):
        return "hdr_pipe"
    if head.startswith((b"SDPX", b"XPDS")):
        return "dpx_pipe"
    if re.match(rb"^P[Ff]\s+\d+\s+\d+\s+[+-]?[\d.]+\s", head):
        return "pfm_pipe"
    if head.startswith(b"SIMPLE  =") and b"BITPIX  =" in head and b"NAXIS   =" in head:
        return "fits"
    return ""


def media_input(tools, path, extra=()):
    formats = ",".join(tools["demuxers"])
    if not formats:
        raise Problem("FFmpeg and FFprobe are required for this file.", "dependency")
    if "-f" not in extra and any(ch in str(path) for ch in "{}[]%*?"):
        with Path(path).open("rb") as file:
            reader = still_demuxer(file.read(2880))
        if reader and reader in tools["demuxers"]:
            extra = ["-f", reader, *extra]
    return [
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        formats,
        "-max_alloc",
        "536870912",
        *extra,
        "-i",
        str(path),
    ]
