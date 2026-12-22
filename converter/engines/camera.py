"""Shared LibRaw camera development for prints, previews and 16-bit exports."""

from __future__ import annotations

import shutil

from ..discovery import media_input
from ..domain import Field, Problem
from ..safety import check_pixels


def fields():
    yield Field(
        "white_balance",
        "White balance",
        "camera",
        [("camera", "As shot"), ("auto", "Automatic"), ("daylight", "Daylight")],
        section="Develop RAW",
        hint="As shot uses the camera setting when available.",
    )
    yield Field(
        "tone",
        "Rendering",
        "display",
        [
            ("display", "Display · automatic brightness"),
            ("fixed", "Display · fixed brightness"),
            ("linear", "Linear RGB · fixed brightness"),
        ],
        section="Develop RAW",
        hint="Linear output looks dark in standard viewers. No ICC profile is embedded.",
    )
    yield Field(
        "raw_exposure",
        "Exposure (stops)",
        0.0,
        bounds=(-2, 3),
        section="Develop RAW",
        hint="One stop doubles the exposure. Brightest details may clip.",
    )
    yield Field(
        "demosaic",
        "Demosaicing",
        "auto",
        [
            ("auto", "Decoder default"),
            ("linear", "Bilinear"),
            ("ahd", "Adaptive homogeneity"),
            ("dcb", "DCB"),
        ],
        section="Develop RAW",
        hint="Applies to supported color filter arrays.",
    )
    yield Field(
        "highlight",
        "Highlights",
        "clip",
        [("clip", "Clip"), ("blend", "Blend"), ("rebuild", "Reconstruct")],
        section="Develop RAW",
        hint="Reconstruction estimates missing color in clipped highlights.",
    )


def develop(info, settings=None, *, bits=8):
    import rawpy

    s = settings or {}
    tone = s.get("tone", "display")
    balance = s.get("white_balance", "camera")
    algo = s.get("demosaic", "auto")
    adjust = s.get("raw_exposure", 0)
    mode = {
        "clip": rawpy.HighlightMode.Clip,
        "blend": rawpy.HighlightMode.Blend,
        "rebuild": rawpy.HighlightMode.ReconstructDefault,
    }
    try:
        with rawpy.RawPy() as raw:
            raw.open_file(info.path)
            check_pixels(raw.sizes.raw_width, raw.sizes.raw_height)
            check_pixels(raw.sizes.width, raw.sizes.height)
            raw.unpack()
            pixels = raw.postprocess(
                use_camera_wb=balance == "camera",
                use_auto_wb=balance == "auto",
                output_bps=bits,
                output_color=rawpy.ColorSpace.sRGB,
                demosaic_algorithm=None if algo == "auto" else rawpy.DemosaicAlgorithm[algo.upper()],
                no_auto_bright=tone != "display",
                gamma=(1.0, 1.0) if tone == "linear" else (2.4, 12.92),
                exp_shift=2.0**adjust if adjust else None,
                highlight_mode=mode[s.get("highlight", "clip")],
            )
    except (rawpy.LibRawError, rawpy.NotSupportedError) as exc:
        raise Problem(
            "Unable to develop the camera image. Try the default demosaicing method.", "feature", str(exc)
        ) from exc
    if pixels.ndim != 3 or pixels.shape[2] != 3 or pixels.dtype.itemsize * 8 != bits:
        raise Problem("No usable RGB output from this camera sensor.", "feature")
    check_pixels(pixels.shape[1], pixels.shape[0])
    return pixels


def high_depth(c):
    pixels = develop(c.info, c.settings, bits=16)
    h, w = pixels.shape[:2]
    if shutil.disk_usage(c.work).free < pixels.nbytes + (64 << 20):
        raise Problem("Not enough space to develop this camera image.", "disk")
    raw = c.work / "sensor.rgb"
    with raw.open("xb") as out:
        pixels.astype("<u2", copy=False).tofile(out)
    c.metrics.update(raw_rendering=c.settings["tone"], white_balance=c.settings["white_balance"])
    args = media_input(
        c.tools,
        raw,
        [
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb48le",
            "-video_size",
            f"{w}x{h}",
            "-threads",
            str(c.threads),
        ],
    )
    return args, dict(width=w, height=h, pix_fmt="rgb48le")
