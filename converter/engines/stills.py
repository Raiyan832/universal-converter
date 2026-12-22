"""Single-frame formats handled by dedicated codecs rather than Pillow writers."""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

from ..detect import open_raster, probe
from ..discovery import media_input
from ..domain import Field, Problem, Route
from ..process import run
from ..safety import check_pixels
from . import camera, media, sample_range

ENGINES = {"encode-image", "develop"}
# Extension -> display label, encoder, FFprobe codec, decoder, demuxer
CODECS = {
    "jxl": ("JPEG XL", "libjxl", "jpegxl", "libjxl", "jpegxl_pipe"),
    "jls": ("JPEG-LS", "jpegls", "jpegls", "jpegls", "jpegls_pipe"),
    "exr": ("OpenEXR", "exr", "exr", "exr", "exr_pipe"),
    "hdr": ("Radiance HDR", "hdr", "hdr", "hdr", "hdr_pipe"),
    "dpx": ("Digital Picture Exchange", "dpx", "dpx", "dpx", "dpx_pipe"),
    "fits": ("FITS image", "fits", "fits", "fits", "fits"),
    "pfm": ("Portable FloatMap", "pfm", "pfm", "pfm", "pfm_pipe"),
}
OPAQUE = {"hdr", "pfm", "jls"}
ALL_CODECS = CODECS | {
    "png": ("PNG · 16-bit RAW development", "png", "png", "png", "png_pipe"),
    "tiff": ("TIFF · 16-bit RAW development", "tiff", "tiff", "tiff", "tiff_pipe"),
}


def routes(info, tools):
    if info.kind not in ("image", "camera", "codec-image") or not tools.get("ffmpeg"):
        return
    if info.fmt == "svg" and not tools.get("resvg_py"):
        return
    direct = (
        info.details.get("precision") == 16
        and not info.details.get("exif")
        and info.details.get("frames") == 1
    )
    codecs = ALL_CODECS if info.kind == "camera" or direct else CODECS
    for ext, (title, encoder, _, decoder, demuxer) in codecs.items():
        muxer = "fits" if ext == "fits" else "image2"
        if not (
            encoder in tools["encoders"]
            and muxer in tools["muxers"]
            and decoder in tools["decoders"]
            and demuxer in tools["demuxers"]
        ):
            continue
        notes = ["One frame. Profiles, metadata and non-image data can be lost."]
        if ext in OPAQUE:
            notes.append("Alpha is discarded.")
        if ext in ("exr", "hdr", "pfm"):
            notes.append(
                "Converts sample values without inferring exposure or a scene-linear color space."
            )
        if ext == "hdr":
            notes.append("RGBE is lossy.")
        if ext == "exr":
            notes.append("RGB is associated with alpha. Fully transparent pixels can lose hidden color.")
        if ext == "fits":
            notes.append("Writes display pixels only. No scientific calibration.")
        if ext == "jls":
            notes.append("Color output uses 8-bit channels.")
        if info.kind == "camera":
            notes.append("Develops the sensor data into an RGB image.")
        if direct and ext not in CODECS:
            title = f"{ext.upper()} · 16-bit"
        engine = "develop" if info.kind == "camera" and ext not in CODECS else "encode-image"
        yield Route(engine, ext, title, "Image", " ".join(notes))


def fields(info, route, tools):
    if info.kind == "camera":
        yield from camera.fields()
    if info.details.get("frames", 1) > 1:
        yield Field("frame", "Frame", 1, bounds=(1, info.details["frames"]))
    if route.target == "jxl":
        yield Field(
            "distance",
            "JPEG XL distance",
            0.0,
            bounds=(0, 15),
            hint="0 encodes the input pixels losslessly. Larger values reduce quality and size.",
        )
        yield Field("effort", "Encoding effort", 7, bounds=(1, 9), hint="Higher settings take longer.")
    elif route.target == "exr":
        yield Field(
            "precision", "Sample type", "float", [("float", "32-bit float"), ("half", "16-bit half")]
        )
        yield Field(
            "compression",
            "Compression",
            "zip16",
            [
                ("zip16", "ZIP · 16 rows"),
                ("zip1", "ZIP · 1 row"),
                ("rle", "Run length"),
                ("none", "None"),
            ],
        )
    elif route.target == "dpx":
        yield Field(
            "depth",
            "RGB channel depth",
            0,
            [(0, "Automatic"), (10, "10 bits"), (12, "12 bits"), (16, "16 bits")],
            hint="A fixed RGB depth removes transparency.",
        )
    yield from media.fields(info, Route("decode-image", route.target, route.label, route.group), tools)


def rendered(info, tools):
    """Bridge to the 8-bit image workflows. Keep high precision on direct codec routes."""
    if not tools or not tools.get("ffmpeg"):
        raise Problem("FFmpeg is needed to decode this image.", "dependency")
    w, h = info.details["width"], info.details["height"]
    check_pixels(w, h)
    with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="render-") as scratch:
        if sample_range.float_format(info):
            inputs = sample_range.render_args(info, tools, Path(scratch), {}, 2, 8)
        else:
            inputs = media_input(tools, info.file, ["-threads", "2"])
        data = run(
            [
                tools["ffmpeg"],
                "-nostdin",
                "-loglevel",
                "error",
                "-xerror",
                *inputs,
                "-an",
                "-sn",
                "-dn",
                "-frames:v",
                "1",
                "-c:v",
                "png",
                "-threads",
                "2",
                "-pix_fmt",
                "rgba",
                "-f",
                "image2pipe",
                "pipe:1",
            ],
            max_bytes=w * h * 5 + (1 << 20),
            timeout=120,
        )
    with open_raster(io.BytesIO(data)) as image:
        image.load()
        return image.copy()


def source(c):
    if c.info.kind == "codec-image" or (
        (c.info.fmt == "png" or (c.info.fmt == "tiff" and c.info.details.get("precision") == 16))
        and not c.info.details.get("exif")
        and c.info.details.get("frames") == 1
    ):
        return c.src
    from .images import pages

    im = next(pages(c.info, str(c.settings.get("frame", 1)), tools=c.tools))
    if im.mode not in {"L", "LA", "RGB", "RGBA", "I;16"}:
        im = im.convert("RGBA" if "A" in im.getbands() or "transparency" in im.info else "RGB")
    for key in ("exif", "icc_profile", "xmp", "comment"):
        im.info.pop(key, None)
    file = c.work / "developed.png"
    im.save(file, "PNG", compress_level=1)
    if c.info.details.get("precision", 8) > 8:
        c.warn("The rendered source may be reduced to 8 bits per channel before encoding.")
    return file


def execute(c):
    target = c.target
    s = c.settings
    codec = ALL_CODECS[target][1]
    c.report(0.02, "Preparing image samples")
    if c.info.kind == "camera":
        inputs, frame = camera.high_depth(c)
    else:
        file = source(c)
        frame = next((f for f in probe(file, c.tools)["streams"] if f["type"] == "video"), None)
        if not frame or not frame.get("pix_fmt"):
            raise Problem("Unable to determine the source image channels.", "codec")
        inputs = media.input_args(c, file)
    filters = media.geometry(c, (frame["width"], frame["height"]))
    if target in sample_range.INTEGER_TARGETS and sample_range.float_format(c.info):
        inputs = sample_range.render_args(c.info, c.tools, c.work, s, c.threads, 16, c.warn)
    elif target in {"exr", "hdr", "pfm"} or (target == "jxl" and sample_range.float_format(c.info)):
        inputs, filters = sample_range.float_args(c, inputs, frame, filters)
    args = [
        "-xerror",
        *inputs,
        "-map",
        "0:v:0",
        "-an",
        "-dn",
        "-sn",
        "-frames:v",
        "1",
        "-map_metadata",
        "-1",
        "-c:v",
        codec,
    ]
    if filters:
        args += ["-vf", ",".join(filters)]
    if target == "jxl":
        args += ["-distance", str(s["distance"]), "-effort", str(s["effort"])]
    elif target == "exr":
        args += ["-compression", s["compression"], "-format", s["precision"]]
    elif target == "dpx" and s["depth"]:
        args += ["-pix_fmt", "rgb48le" if s["depth"] == 16 else f"gbrp{s['depth']}le"]
    args += ["-f", "fits"] if target == "fits" else ["-f", "image2", "-update", "1"]
    media.ff(c, args, c.output, label=f"Encoding {ALL_CODECS[target][0]}")


def verify(c):
    result = probe(c.output, c.tools)
    streams = [s for s in result["streams"] if s["type"] == "video"]
    target = c.target
    if len(streams) != 1 or streams[0]["codec"] != ALL_CODECS[target][2]:
        raise Problem(f"Unexpected codec in {target.upper()} image.", "verification")
    image = streams[0]
    w, h = image["width"], image["height"]
    check_pixels(w, h)
    expected = c.metrics["width"], c.metrics["height"]
    if (w, h) != expected:
        raise Problem("Incorrect image dimensions.", "verification")
    if c.route.engine == "develop" and image["pix_fmt"] not in {"rgb48le", "rgb48be"}:
        raise Problem("The selected encoder could not retain 16-bit RGB.", "verification")
    if target in {"png", "tiff"} and not image["pix_fmt"].startswith(
        ("rgb48", "rgba64", "gray16", "ya16")
    ):
        raise Problem("The selected encoder did not retain 16-bit channels.", "verification")
    if target in {"exr", "pfm", "hdr"} or (target == "jxl" and sample_range.float_format(c.info)):
        if image["pix_fmt"] not in sample_range.FLOAT_SAMPLES:
            raise Problem("The encoder did not preserve floating-point channels.", "verification")
    run(
        [
            c.tool("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            *media.input_args(c, c.output),
            "-frames:v",
            "1",
            "-f",
            "null",
            "-",
        ],
        timeout=180,
    )
    return dict(format=target.upper(), width=w, height=h, pixel_format=image["pix_fmt"], frames=1)
