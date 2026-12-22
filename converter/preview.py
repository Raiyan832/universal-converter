"""Bounded, inert previews. No user HTML is handed to a display widget."""

from __future__ import annotations

import base64
import io
import wave

from .discovery import media_input, tracker_args
from .domain import Info, Problem, page_indices
from .process import run


def cue_audio(info, tools, stream, start, end, channel=None):
    """Decode a selected interval for in-memory listening. No external media links."""
    info.check()
    track = next((s for s in info.streams("audio") if s["index"] == stream), None)
    if type(stream) is not int or not track:
        raise Problem("Select a valid audio track.", "settings")
    if channel is not None and (
        type(channel) is not int or not 1 <= channel <= min(16, track.get("channels", 1))
    ):
        raise Problem("This audio track does not have the requested channel.", "settings")
    if (
        type(start) not in (int, float)
        or type(end) not in (int, float)
        or not 0 <= start < end < 1e9
        or end - start > 30.001
    ):
        raise Problem("Choose a playback range of up to 30 seconds.", "settings")
    if not tools.get("ffmpeg"):
        raise Problem("FFmpeg is needed to listen to a cue.", "dependency")
    raw = tracker_args(info.details.get("container"))
    if "raw_args" in info.details:
        from .detect import raw_input

        raw = raw_input(info.path, tools, info.details["raw_spec"]).details["raw_args"]
    rate = 24000
    seek = ["-ss", str(start)]
    tracker = info.details.get("container") in {"libopenmpt", "libmodplug"}
    if not tracker:
        raw = [*raw, *seek]
    args = [
        tools["ffmpeg"],
        "-v",
        "error",
        "-nostdin",
        "-threads",
        "2",
        *media_input(tools, info.file, raw),
        *(seek if tracker else []),
        "-map",
        f"0:{stream}",
        "-t",
        str(end - start),
        *(["-af", f"pan=mono|c0=c{channel - 1}"] if channel else []),
        "-ac",
        "1",
        "-ar",
        str(rate),
        "-c:a",
        "pcm_s16le",
        "-f",
        "s16le",
        "pipe:1",
    ]
    samples = run(args, timeout=20, max_bytes=rate * 2 * 31)
    if not samples:
        raise Problem("No audio at this time. Check the recording and cue timing.", "empty")
    with io.BytesIO() as out:
        with wave.open(out, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", ""))
            wav.writeframes(samples)
        return out.getvalue()


IMAGE_OUTPUTS = {"image", "encode-image", "develop", "decode-image"}


def compare_images(request, tools, work, report):
    """Validate a real candidate file inside the disposable worker. Nothing is published."""
    from .detect import detect
    from .registry import match
    from .worker import convert

    source = request.files[0]
    route = match(source, request.route, tools)
    if route.engine not in IMAGE_OUTPUTS:
        raise Problem("Choose an image output for comparison.", "direction")
    result = convert(request, tools, work, report)
    path = work / ("result." + result["extension"])
    out = detect(path, tools)
    frames = source.details.get("frames", 1)
    selection = request.options.get("pages") or str(request.options.get("frame", 1))
    frame = page_indices(selection, frames)[0] + 1
    bounds = (1056, 700)
    before = preview(source, tools, bounds=bounds, frame=frame)
    after = preview(out, tools, bounds=bounds)
    source.check()
    if not before or not after:
        raise Problem("Cannot display a preview of this format.", "feature")
    return dict(
        original=before,
        output=after,
        size=out.size,
        width=out.details["width"],
        height=out.details["height"],
        frames=out.details.get("frames", 1),
        frame=frame,
        warnings=result["warnings"],
    )


def preview(info: Info, tools, *, bounds=(560, 340), frame=1):
    from PIL import Image

    from .engines import images, pdf, sample_range

    if info.kind in images.PICTURES and (info.kind != "codec-image" or sample_range.float_format(info)):
        image = next(images.pages(info, str(frame), tools=tools))
    elif info.kind == "bitmap-subtitle":
        from .engines.bitmap import preview_picture

        image = preview_picture(info)
    elif info.kind == "fixed" and tools.get("fontTools"):
        from .engines.xps import rendered

        image = next(
            rendered(
                info, [0], min(96, 72 * 460 / max(1, *info.details["page_points"])), lambda message: None
            )
        )
    elif info.kind == "pdf":
        image = next(pdf.rendered(info, [0], min(96, 72 * 460 / max(1, *info.details["page_points"]))))
    elif info.kind in ("video", "audio", "codec-image"):
        args = [
            tools["ffmpeg"],
            "-v",
            "error",
            "-nostdin",
            "-threads",
            "2",
            *media_input(
                tools,
                info.file,
                info.details.get("raw_args", tracker_args(info.details.get("container"))),
            ),
        ]
        if info.kind == "audio":
            args.extend(
                [
                    "-filter_complex",
                    "[0:a:0]atrim=duration=30,aresample=8000,showwavespic=s=480x128:colors=0x26b198",
                ]
            )
        else:
            args += [
                "-map",
                "0:V:0",
                "-vf",
                f"scale={bounds[0]}:{bounds[1]}:force_original_aspect_ratio=decrease",
            ]
        data = run([*args, "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"], timeout=15)
        image = Image.open(io.BytesIO(data))
    else:
        return ""
    image = images.display_depth(image)
    image.thumbnail(bounds, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.convert("RGBA").save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")
