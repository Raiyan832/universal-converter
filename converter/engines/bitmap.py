"""Export timed subtitle pictures as PNGs or recognize their text with Tesseract."""

from __future__ import annotations

import io
import json
import zipfile
from contextlib import ExitStack, closing

from ..domain import Field, Problem, Route
from ..safety import MAX_EXPANDED
from . import captions, ocr, subpictures

ENGINES = {"bitmap"}
LABELS = {subpictures.DVD: "DVD", subpictures.PGS: "Blu-ray PGS"}


def routes(info, tools):
    tracks = subpictures.streams(info)
    if not tracks:
        return
    supported = tools.get("bitmap_subtitles", [])
    need = (
        ""
        if any(subpictures.CODECS[s["codec"]] in supported for s in tracks)
        else "Install PyAV with the matching picture subtitle decoder."
    )
    yield Route(
        "bitmap",
        "zip",
        "Subtitle pictures · PNG and timing",
        "Subtitles",
        "One transparent image per display with a JSON index. Animated effects and some colors may change.",
        requires=need,
    )
    for ext in ("srt", "vtt", "json", "csv", "txt", "md", "docx", "pdf"):
        yield Route(
            "bitmap",
            ext,
            captions.EXPORTS[ext] + " · picture OCR",
            "Subtitles",
            "Recognizes a timed picture track. Review errors and unreadable captions. Position, colors and styling are lost.",
            requires=need or ocr.requirement(tools),
        )


def fields(info, route, tools):
    tracks = []
    for s in subpictures.streams(info):
        if subpictures.CODECS[s["codec"]] not in tools.get("bitmap_subtitles", []):
            continue
        tags = s.get("tags", {})
        label = " · ".join(
            str(v)
            for v in (f"#{s['index']}", LABELS[s["codec"]], tags.get("language"), tags.get("title"))
            if v
        )
        tracks.append((s["index"], label))
    if tracks:
        yield Field("subtitle_stream", "Picture track", tracks[0][0], tracks, section="Subtitles")
    if route.target != "zip":
        yield from ocr.recognition_fields(tools, 6)
        yield Field(
            "ink",
            "Letter color",
            "light",
            [("light", "Light letters"), ("dark", "Dark letters"), ("alpha", "Use opacity only")],
            section="Recognition",
            hint="White or yellow lettering is common. Use opacity for flat text without an outline.",
        )
        yield from captions.export_fields(route.target)


def preview_picture(info):
    from PIL import Image

    with closing(subpictures.displays(info, subpictures.streams(info)[0], lambda _: None)) as displays:
        first = next(displays, None)
        if not first:
            raise Problem("No subtitle images were found.", "empty")
        canvas = Image.new("RGB", (first.image.width + 24, first.image.height + 24), "#475466")
        canvas.paste(first.image, (12, 12), mask=first.image.getchannel("A"))
        return canvas


def read_text(api, image, ink):
    from PIL import Image, ImageOps

    alpha = image.getchannel("A")
    if ink == "alpha":
        mask = alpha
    else:
        mask = Image.new("L", image.size, 0)
        gray = image.convert("L")
        if ink == "dark":
            gray = ImageOps.invert(gray)
        mask.paste(gray, mask=alpha)
    box = mask.getbbox()
    if not box:
        return "", 0
    scan = ImageOps.invert(ImageOps.autocontrast(mask.crop(box)))
    if scan.height < 48 and scan.width < 3200:
        scan = scan.resize((scan.width * 2, scan.height * 2), Image.Resampling.LANCZOS)
    scan = ImageOps.expand(scan, 22, 255)
    api.SetImage(scan)
    api.SetSourceResolution(150)
    text = (api.GetUTF8Text() or "").strip()
    confidence = max(0, min(100, api.MeanTextConf())) / 100 if text else 0
    return text, confidence


def execute(c):
    stream = next(s for s in subpictures.streams(c.info) if s["index"] == c.settings["subtitle_stream"])
    c.metrics.update(subtitle_stream=stream["index"], picture_codec=stream["codec"])
    duration = c.info.details.get("duration", 0)
    count = stream.get("cues", 0)
    records = []
    unreadable = total = 0
    with ExitStack() as stack:
        archive = None
        if c.target == "zip":
            archive = stack.enter_context(zipfile.ZipFile(c.output, "w"))
        else:
            c.report(0.01, "Loading OCR language")
            api, _ = ocr._api(c, stack)
        if c.info.fmt == "vobsub":
            c.warn("Custom VobSub playback settings such as scaling and color overrides are omitted.")
        displays = stack.enter_context(closing(subpictures.displays(c.info, stream, c.warn)))
        for i, display in enumerate(displays, 1):
            record = {"start": display.start, "end": display.end}
            if display.estimated:
                record["estimated_stop"] = True
            image = display.image
            if archive:
                name = f"caption-{i:05d}.png"
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                total += buffer.tell()
                if total > MAX_EXPANDED:
                    raise Problem("The subtitle image set exceeds the archive limit.", "limit")
                archive.writestr(name, buffer.getbuffer())
                record.update(file=name, x=display.x, y=display.y, width=image.width, height=image.height)
            else:
                text, confidence = read_text(api, image, c.settings["ink"])
                if not text:
                    unreadable += 1
                    record["unreadable"] = True
                record.update(text=text or "[unreadable caption]", confidence=confidence)
            records.append(record)
            fraction = i / count if count else display.start / duration if duration else i / (i + 100)
            c.report(min(0.95, 0.04 + 0.9 * fraction), f"Reading subtitle picture {i}")
        if not records:
            raise Problem("No visible subtitle pictures were decoded.", "empty")
        c.metrics["pictures"] = len(records)
        if archive:
            index = {"stream": stream["index"], "codec": stream["codec"], "pictures": records}
            archive.writestr("timing.json", json.dumps(index, indent=2, allow_nan=False).encode())
            c.metrics["entries"] = len(records) + 1
            return
    if unreadable == len(records):
        raise Problem(
            "No caption text recognized. Check the language and letter color or save the images.", "empty"
        )
    if unreadable:
        c.warn(f"Marked {unreadable} empty readings as [unreadable caption]. Check the original images.")
    if any(r["confidence"] < 0.65 for r in records):
        c.warn("Some captions have low OCR confidence. Check the text and timings.")
    c.metrics["unreadable"] = unreadable
    captions.write_cues(c, records, metadata={"source": "bitmap-ocr"})


def verify_pictures(c, z):
    from PIL import Image

    from ..safety import check_zip
    from ..verify import require

    check_zip(z)
    records = json.loads(z.read("timing.json"))["pictures"]
    require(len(records) == c.metrics["pictures"], "Subtitle picture index count changed.")
    previous = 0
    for i, record in enumerate(records, 1):
        name = f"caption-{i:05d}.png"
        require(
            record["file"] == name and previous <= record["start"] < record["end"],
            "Invalid subtitle timing or image name.",
        )
        previous = record["end"]
        with z.open(name) as stream, Image.open(stream) as picture:
            require(
                picture.format == "PNG"
                and picture.mode == "RGBA"
                and picture.size == (record["width"], record["height"]),
                "Incorrect subtitle image format or dimensions.",
            )
            picture.verify()
