"""Range and channel conversions for floating-point still images.

FFmpeg's implicit video range conversion can shift gray levels or clip float RGB
before the chosen codec sees it. Keep channel values in float until the output
needs integers. Use bounded strips and disk-backed raw frames.
"""

from __future__ import annotations

import mmap
import shutil
from pathlib import Path

from ..discovery import media_input
from ..domain import Field, Problem
from ..process import run
from ..safety import check_pixels

INTEGER_TARGETS = {"png", "jpg", "webp", "tiff", "jls", "dpx", "fits"}
FLOAT_SAMPLES = {"grayf32le": 1, "gbrpf32le": 3, "gbrapf32le": 4, "rgbf32le": 3, "rgbaf32le": 4}
FLOAT_SAMPLES.update({fmt.replace("32", "16"): n for fmt, n in FLOAT_SAMPLES.items()})
LAYOUT = {
    8: {1: "gray", 3: "rgb24", 4: "rgba"},
    16: {1: "gray16le", 3: "rgb48le", 4: "rgba64le"},
    32: {1: "grayf32le", 3: "gbrpf32le", 4: "gbrapf32le"},
}
DTYPES = {8: "u1", 16: "<u2", 32: "<f4"}
PACKED_FLOAT = {1: "grayf32le", 3: "rgbf32le", 4: "rgbaf32le"}


def float_format(info):
    if info.kind == "codec-image" and (streams := info.streams("video")):
        fmt = streams[0].get("pix_fmt", "")
        if fmt in FLOAT_SAMPLES:
            return fmt
    return ""


def fields(info):
    if float_format(info):
        yield Field(
            "exposure",
            "Exposure (stops)",
            0.0,
            bounds=(-32, 32),
            section="Float image",
            hint="One stop doubles brightness. Values outside 0 to 1 are clipped after adjustment.",
        )
        yield Field(
            "curve",
            "Output transfer",
            "keep",
            [("keep", "Keep sample values"), ("srgb", "Linear to sRGB")],
            section="Float image",
            hint="Choose sRGB only for scene-linear input. Alpha stays linear.",
        )


def _layout(fmt):
    if fmt in FLOAT_SAMPLES:
        return (16 if "f16" in fmt else 32), FLOAT_SAMPLES[fmt]
    return next((depth, n) for depth, layouts in LAYOUT.items() for n, v in layouts.items() if v == fmt)


def _transform(src, dest, in_fmt, out_fmt, size, settings, associated, hdr):
    import numpy as np

    w, h = size
    bits, channels = _layout(in_fmt)
    depth, out_channels = _layout(out_fmt)
    planar = in_fmt.startswith("gbr")
    shape = (channels, h, w) if planar else (h, w, channels)
    dtype = "<f2" if "f16" in in_fmt else DTYPES[bits]
    raw = np.ndarray(shape, dtype=dtype, buffer=src)
    multiplier = 2.0 ** settings.get("exposure", 0.0)
    srgb = settings.get("curve") == "srgb"
    step = max(1, (1 << 19) // (w * max(channels, out_channels)))
    clipped = False
    for y in range(0, h, step):
        if planar:
            strip = raw[[2, 0, 1, 3][:channels], y : y + step, :]
            values = np.moveaxis(strip, 0, -1).astype("<f4", copy=False)
        else:
            values = raw[y : y + step].astype("<f4", copy=True)
        if in_fmt not in FLOAT_SAMPLES:
            values /= (1 << bits) - 1
        color = values[..., :3]
        with np.errstate(over="ignore", invalid="ignore"):
            if associated and channels == 4:
                # OpenEXR stores premultiplied RGB. Preserve nonzero light at zero alpha.
                alpha = values[..., 3:]
                np.divide(color, alpha, out=color, where=alpha != 0)
            color *= multiplier
        if out_channels == 3:
            values = np.repeat(color, 3, axis=2) if channels == 1 else color
        if not np.isfinite(values).all():
            clipped = True
            np.nan_to_num(values, copy=False, nan=0.0, posinf=1.0, neginf=0.0)
        if depth < 32:
            if values.min() < 0 or values.max() > 1:
                clipped = True
                np.clip(values, 0, 1, out=values)
            if srgb:
                color[:] = np.where(
                    color <= 0.0031308, color * 12.92, 1.055 * np.power(color, 1 / 2.4) - 0.055
                )
            values = np.rint(values * ((1 << depth) - 1)).astype(DTYPES[depth])
        elif hdr and values.min() < 0:
            clipped = True
            np.maximum(values, 0, out=values)
        elif settings.get("precision") == "half":
            if np.max(np.abs(values)) > 65504:
                clipped = True
                np.clip(values, -65504, 65504, out=values)
            # The EXR encoder truncates float32 mantissas. Round nearest first.
            values = values.astype("<f2").astype("<f4")
        if out_fmt.startswith("gbr"):
            for plane, index in enumerate((1, 2, 0, 3)[:out_channels]):
                dest.seek((plane * h + y) * w * 4)
                dest.write(values[..., index].tobytes())
        else:
            dest.write(values.tobytes(order="C"))
    return clipped


def _prepare(
    tools,
    work,
    inputs,
    threads,
    size,
    in_fmt,
    out_fmt,
    *,
    name="samples",
    settings=None,
    associated=False,
    hdr=False,
    filters=(),
    warn=None,
):
    w, h = size
    check_pixels(w, h)

    def byte_count(layout):
        bits, channels = _layout(layout)
        return w * h * channels * (bits // 8)

    if shutil.disk_usage(work).free < byte_count(in_fmt) + byte_count(out_fmt) + (64 << 20):
        raise Problem("Not enough temporary space to render floating-point samples.", "disk")
    raw, packed = work / (name + ".in"), work / (name + ".raw")
    args = [
        tools["ffmpeg"],
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-n",
        "-filter_threads",
        str(threads),
        *inputs,
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
    ]
    if filters:
        args += ["-vf", ",".join(filters)]
    run(
        [*args, "-c:v", "rawvideo", "-threads", "1", "-pix_fmt", in_fmt, "-f", "rawvideo", raw],
        timeout=180,
    )
    if raw.stat().st_size != byte_count(in_fmt):
        raise Problem("The decoded image has an unexpected sample layout or size.", "corrupt")
    with raw.open("rb") as source, packed.open("xb") as dest:
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            clipped = _transform(mapped, dest, in_fmt, out_fmt, size, settings or {}, associated, hdr)
    raw.unlink()
    if clipped and warn:
        warn(
            "Floating-point values outside the output range were clipped or replaced. Check exposure and highlights."
        )
    return media_input(
        tools,
        packed,
        ["-threads", str(threads), "-f", "rawvideo", "-pixel_format", out_fmt, "-video_size", f"{w}x{h}"],
    )


def render_args(info, tools, work: Path, settings, threads, depth, warn=None):
    fmt = float_format(info)
    size = info.details["width"], info.details["height"]
    inputs = media_input(tools, info.file, ["-threads", str(threads)])
    return _prepare(
        tools,
        work,
        inputs,
        threads,
        size,
        fmt,
        LAYOUT[depth][FLOAT_SAMPLES[fmt]],
        settings=settings,
        associated=info.fmt == "exr",
        warn=warn,
    )


def float_args(c, inputs, frame, filters):
    """Normalize full-range integers or preserve unbounded float channels."""
    fmt = frame["pix_fmt"]
    size = frame["width"], frame["height"]
    if fmt in FLOAT_SAMPLES:
        channels = FLOAT_SAMPLES[fmt]
    else:
        alpha = fmt.startswith(("rgba", "bgra", "gbrap", "argb", "abgr", "ya", "pal", "yuva"))
        channels = 4 if alpha else 1 if fmt.startswith(("gray", "mono")) else 3
        depth = (
            8
            if fmt
            in {
                "gray",
                "rgb24",
                "rgba",
                "bgr24",
                "bgra",
                "pal8",
                "ya8",
                "gbrp",
                "gbrap",
                "monob",
                "monow",
            }
            else 16
        )
        fmt = LAYOUT[depth][channels]
    if c.target == "hdr" or (channels == 4 and c.target == "pfm"):
        channels = 3
    # JPEG XL takes packed float channels, but scaling and rotation require planar GBR.
    repack = c.target == "jxl" and channels > 1 and filters
    out_fmt = (PACKED_FLOAT if c.target == "jxl" and not repack else LAYOUT[32])[channels]
    args = _prepare(
        c.tools,
        c.work,
        inputs,
        c.threads,
        size,
        fmt,
        out_fmt,
        associated=c.info.fmt == "exr",
        settings=c.settings,
        hdr=c.target == "hdr",
        warn=c.warn,
    )
    if repack:
        final = c.metrics["width"], c.metrics["height"]
        args = _prepare(
            c.tools,
            c.work,
            args,
            c.threads,
            final,
            out_fmt,
            PACKED_FLOAT[channels],
            filters=filters,
            name="resized",
            warn=c.warn,
        )
        filters = []
    return args, filters
