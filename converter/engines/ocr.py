"""Local Tesseract OCR for images, multipage PDF, comics and timed video frames."""

from __future__ import annotations

import csv
import json
import math
import os
import shutil
from contextlib import ExitStack, closing
from functools import lru_cache
from pathlib import Path

from ..domain import Context, Field, Problem, Route, page_indices
from ..resources import verified_model
from . import captions, documents, images, media, pdf

ENGINES = {"ocr", "screen"}
TEXT = {"txt": "Plain text", "docx": "Editable Word document", "md": "Markdown"}
LAYOUT = {
    "pdf": "Searchable PDF",
    "json": "Word boxes and confidence",
    "csv": "Word positions",
    "xlsx": "Reconstruct table",
}
NAMES = {
    "eng": "English",
    "deu": "German",
    "fra": "French",
    "spa": "Spanish",
    "por": "Portuguese",
    "rus": "Russian",
    "ita": "Italian",
    "jpn": "Japanese",
    "chi_sim": "Chinese (simplified)",
    "chi_tra": "Chinese (traditional)",
    "ara": "Arabic",
    "kor": "Korean",
    "hin": "Hindi",
    "ben": "Bengali",
    "ukr": "Ukrainian",
    "urd": "Urdu",
    "heb": "Hebrew",
    "tur": "Turkish",
    "vie": "Vietnamese",
    "ell": "Greek",
    "pol": "Polish",
    "nld": "Dutch",
    "swe": "Swedish",
    "dan": "Danish",
    "fin": "Finnish",
    "nor": "Norwegian",
    "tha": "Thai",
    "tam": "Tamil",
    "ind": "Indonesian",
    "fas": "Persian",
    "ces": "Czech",
    "hun": "Hungarian",
    "ron": "Romanian",
    "bul": "Bulgarian",
    "slk": "Slovak",
    "kat": "Georgian",
    "mar": "Marathi",
    "guj": "Gujarati",
    "tel": "Telugu",
    "mal": "Malayalam",
    "kan": "Kannada",
    "pan": "Punjabi",
    "nep": "Nepali",
    "cat": "Catalan",
    "lat": "Latin",
    "osd": "Orientation detection",
}


def requirement(tools):
    return (
        ""
        if tools.get("tesserocr") and set(tools["models"]["ocr"]) - {"osd"}
        else "Add a Tesseract language in Engines."
    )


def routes(info, tools):
    need = requirement(tools)
    if info.kind == "fixed" and not tools.get("fontTools"):
        need = "Install fontTools to render XPS before recognition."
    if info.kind in images.PICTURES | {"pdf", "fixed"}:
        for ext, label in (TEXT | LAYOUT).items():
            note = "Review recognized text. Handwriting, equations and complex layouts may be inaccurate."
            if ext == "pdf":
                note = "Renders pages and overlays selectable text. Existing vectors, links and signatures are flattened."
            if ext == "xlsx":
                note = "Infers columns from word positions. Check every row and formula."
            yield Route("ocr", ext, label, "OCR", note, requires=need)
    elif info.kind == "video" and tools.get("ffmpeg"):
        for ext in ("txt", "srt", "vtt", "json", "csv", "docx", "pdf"):
            yield Route(
                "screen",
                ext,
                captions.EXPORTS[ext],
                "Screen text",
                "Samples frames at a fixed interval. Brief text may be missed. Identical adjacent readings are grouped.",
                requires=need,
            )


def recognition_fields(tools, layout):
    languages = [(k, NAMES.get(k, k)) for k in tools["models"]["ocr"] if k != "osd"] or [
        ("eng", "English")
    ]
    yield Field("language", "Language", languages[0][0], languages, section="Recognition")
    if len(languages) > 1:
        yield Field("second", "Second language", "", [("", "None"), *languages], section="Recognition")
    yield Field(
        "layout",
        "Reading order",
        layout,
        [
            (3, "Detect layout"),
            (4, "Single column"),
            (6, "Text block"),
            (7, "Single line"),
            (11, "Sparse labels"),
            (12, "Sparse with orientation"),
        ]
        if "osd" in tools["models"]["ocr"]
        else [
            (3, "Detect layout"),
            (4, "Single column"),
            (6, "Text block"),
            (7, "Single line"),
            (11, "Sparse labels"),
        ],
        section="Recognition",
    )


def fields(info, route, tools):
    yield from recognition_fields(tools, 11 if route.engine == "screen" else 3)
    yield Field("contrast", "Enhance contrast", True, section="Preprocessing")
    yield Field(
        "cleanup",
        "Scan cleanup",
        "none" if route.engine == "screen" else "auto",
        [
            ("auto", "Automatic noise detection"),
            ("none", "Off"),
            ("noise", "Smooth grain"),
            ("binary", "Black and white"),
            ("shade", "Remove uneven background"),
        ],
        section="Preprocessing",
        hint="Used for recognition only. Try Off for very small letters.",
    )
    yield Field("invert", "Invert for light text on dark", False, section="Preprocessing")
    if route.engine == "screen":
        yield Field("interval", "Sample every (seconds)", 5.0, bounds=(0.1, 86400))
        yield Field("crop", "Crop (W:H:X:Y)", "", hint="Focus on a specific region")
        yield from media.time_fields()
        yield from media.stream_field(info, "video")
        yield from captions.export_fields(route.target)
    else:
        if "osd" in tools["models"]["ocr"]:
            yield Field("orient", "Detect page rotation", False, section="Preprocessing")
        yield Field("deskew", "Straighten tilted lines", False, section="Preprocessing")
        if info.details.get("pages", 1) > 1 or info.details.get("frames", 1) > 1:
            yield Field("pages", "Pages", "", hint="All, or a range like 1, 3-6")
        if route.target == "pdf" or info.kind in ("pdf", "fixed"):
            yield Field("dpi", "Resolution (dpi)", 250, bounds=(72, 600))
        if route.target in TEXT:
            yield from documents.output_fields(route.target)


def _api(c, stack):
    import tesserocr

    choices = list(dict.fromkeys(k for k in (c.settings["language"], c.settings.get("second")) if k))
    names = list(choices)
    if c.settings.get("orient") or c.settings["layout"] == 12:
        names.append("osd")
    directory = c.work / "languages"
    directory.mkdir(exist_ok=True)
    for key in names:
        path = verified_model("ocr", key) / f"{key}.traineddata"
        shutil.copyfile(path, directory / path.name)
    # The worker runs inside its own staging folder. Tesseract on Windows
    # cannot open every Unicode absolute path through its narrow C API.
    data = directory.name if c.work.samefile(Path.cwd()) else str(directory)
    api = stack.enter_context(
        tesserocr.PyTessBaseAPI(path=data, lang="+".join(choices), psm=c.settings["layout"])
    )
    osd = None
    if c.settings.get("orient"):
        osd = stack.enter_context(
            tesserocr.PyTessBaseAPI(path=data, lang="osd", psm=tesserocr.PSM.OSD_ONLY)
        )
    return api, osd


def recognize_page(c, image, api, osd, dpi):
    from .scan import prepare

    image = images.rgb_flat(image)
    if osd:
        osd.SetImage(image)
        osd.SetSourceResolution(dpi)
        orientation = osd.DetectOrientationScript() or {}
        if orientation.get("orient_conf", 0) >= 5:
            image = image.rotate(orientation["orient_deg"], expand=True, fillcolor="white")
        elif orientation.get("orient_deg"):
            c.warn("Uncertain page orientation. Page rotation left unchanged.")
    image, scan, cleanup, angle = prepare(image, c.settings)
    api.SetImage(scan)
    api.SetSourceResolution(dpi)
    text = (api.GetUTF8Text() or "").strip()
    confidence = api.MeanTextConf()
    words = []
    for row in api.GetTSVText(0).splitlines():
        cols = row.split("\t", 11)
        if len(cols) == 12 and cols[0] == "5" and cols[-1].strip():
            words.append(
                dict(
                    block=int(cols[2]),
                    paragraph=int(cols[3]),
                    line=int(cols[4]),
                    x=int(cols[6]),
                    y=int(cols[7]),
                    width=int(cols[8]),
                    height=int(cols[9]),
                    confidence=round(float(cols[10]), 2),
                    text=cols[11],
                )
            )
    api.Clear()
    return image, dict(
        text=text,
        confidence=confidence,
        words=words,
        width=image.width,
        height=image.height,
        cleanup=cleanup,
        rotation_correction=angle,
    )


@lru_cache
def overlay_font(lang):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    cid = {
        "jpn": "HeiseiMin-W3",
        "kor": "HYSMyeongJo-Medium",
        "chi_sim": "STSong-Light",
        "chi_tra": "MSung-Light",
    }
    if lang in cid:
        pdfmetrics.registerFont(UnicodeCIDFont(cid[lang]))
        return cid[lang]
    folder = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    files = [
        folder / "arial.ttf",
        folder / "segoeui.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    if lang in {"hin", "ben", "mar", "mal", "kan", "tam", "guj", "tel", "pan", "nep"}:
        files.insert(0, folder / "Nirmala.ttf")
    for file in files:
        if file.is_file():
            name = "OCR-" + lang
            pdfmetrics.registerFont(TTFont(name, str(file)))
            return name
    return "Helvetica"


def search_page(c, canvas, image, record, dpi):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth

    factor = 72 / dpi
    w, h = image.width * factor, image.height * factor
    canvas.setPageSize((w, h))
    canvas.drawImage(ImageReader(image), 0, 0, width=w, height=h)
    font = overlay_font(c.settings["language"])
    layer = canvas.beginText()
    layer.setTextRenderMode(3)
    for word in record["words"]:
        size = max(1.0, word["height"] * factor)
        layer.setFont(font, size)
        layer.setTextOrigin(word["x"] * factor, h - (word["y"] + word["height"] * 0.88) * factor)
        width = stringWidth(word["text"], font, size)
        if width:
            layer.setHorizScale(100 * word["width"] * factor / width)
        layer.textOut(word["text"])
    canvas.drawText(layer)
    canvas.showPage()


def infer_rows(words):
    """Group by vertical overlap then split text at wide gutters."""
    rows = []
    for w in sorted(words, key=lambda w: w["y"] + w["height"] / 2):
        center = w["y"] + w["height"] / 2
        if not rows or center - rows[-1][0] > w["height"] * 0.65:
            rows.append((center, []))
        rows[-1][1].append(w)
    for _, line in rows:
        cells = []
        end = None
        for w in sorted(line, key=lambda w: w["x"]):
            if end is None or w["x"] - end > w["height"] * 1.7:
                cells.append(w["text"])
            else:
                cells[-1] += " " + w["text"]
            end = w["x"] + w["width"]
        yield cells


def screen_cues(c, api, capture=None):
    duration = media.segment(c)
    interval = c.settings["interval"]
    if not duration:
        raise Problem("Set a duration to sample a video of unknown length.", "settings")
    if duration / interval > 10000:
        raise Problem(
            "Select a shorter range or increase the interval to stay under 10,000 samples.", "limit"
        )
    filters = media.geometry(c)
    filters.append(f"fps=fps=1/{interval}:start_time=0:round=up")
    args = [
        *media.input_args(c, extra=media.timing(c.settings)),
        "-map",
        f"0:{c.settings['video_stream']}",
        "-vf",
        ",".join(filters),
    ]
    total = min(10000, math.ceil(duration / interval))
    cues = []
    c.metrics["samples"] = 0
    with closing(media.rgb_frames(c, args, total)) as frames:
        for i, im in enumerate(frames):
            with im:
                _, result = recognize_page(c, im, api, None, 150)
                stamp = round(interval * i, 6)
                end = round(min(duration, stamp + interval), 6)
                if result["text"] and end > stamp:
                    confidence = max(0, min(100, result["confidence"])) / 100
                    if (
                        cues
                        and cues[-1]["text"] == result["text"]
                        and abs(cues[-1]["end"] - stamp) < 0.001
                    ):
                        cues[-1]["end"] = end
                        cues[-1]["confidence"] = min(cues[-1]["confidence"], confidence)
                    else:
                        if capture is not None:
                            capture(len(cues), im)
                        cues.append(
                            dict(start=stamp, end=end, text=result["text"], confidence=confidence)
                        )
                c.metrics["samples"] += 1
                c.report(0.05 + 0.9 * (i + 1) / total, f"Reading frame {i + 1} of {total}")
    if any(cue["confidence"] < 0.65 for cue in cues):
        c.warn("Some screen text has low OCR confidence. Check the corresponding video frames.")
    return cues


def execute(c: Context):
    from reportlab.pdfgen.canvas import Canvas

    dpi = c.settings.get("dpi", 250)
    selection = c.settings.get("pages", "")
    total = c.info.details.get("pages", c.info.details.get("frames", 1))
    indices = page_indices(selection, total)
    c.report(0.01, "Loading OCR languages")
    content, scores, table = [], [], []
    with ExitStack() as stack:
        api, osd = _api(c, stack)
        if c.route.engine == "screen":
            cues = screen_cues(c, api)
            if not cues:
                raise Problem(
                    "No screen text recognized. Try a shorter interval, another crop or language.",
                    "empty",
                )
            return captions.write_cues(c, cues)
        if c.info.kind == "fixed":
            from .xps import rendered

            source = rendered(c.info, indices, dpi, c.warn)
        elif c.info.kind == "pdf":
            source = pdf.rendered(c.info, indices, dpi)
        else:
            source = images.pages(c.info, selection, tools=c.tools)
        if c.target == "pdf":
            canvas = Canvas(str(c.output), pageCompression=1, invariant=1)
            canvas.setCreator("Universal Converter")
        elif c.target == "csv":
            handle = stack.enter_context(c.output.open("w", encoding="utf-8-sig", newline=""))
            names = "page block paragraph line x y width height confidence text".split()
            writer = csv.DictWriter(handle, fieldnames=names)
            writer.writeheader()
        for n, im in enumerate(source):
            page_no = indices[n] + 1
            c.report(
                0.05 + 0.88 * n / len(indices),
                f"Recognizing page {page_no}  ·  {n + 1} of {len(indices)}",
            )
            original, record = recognize_page(c, im, api, osd, dpi)
            record["page"] = page_no
            if record["text"]:
                scores.append(record["confidence"])
            if c.target == "pdf":
                search_page(c, canvas, original, record, dpi)
            elif c.target == "csv":
                for word in record["words"]:
                    writer.writerow({**word, "page": page_no, "text": captions.safe_csv(word["text"])})
            elif c.target == "xlsx":
                table.extend([[page_no, *row] for row in infer_rows(record["words"])])
            else:
                content.append(record if c.target == "json" else record["text"])
        if not scores:
            raise Problem("OCR did not find any text. Check orientation, contrast and language.", "empty")
        if min(scores) < 75 or len(scores) < len(indices):
            c.warn("Some pages were blank or had low OCR confidence. Review against the original.")
        c.metrics.update(pages=len(indices), ocr_mean_confidence=round(sum(scores) / len(scores), 1))
        if c.target == "pdf":
            canvas.save()
        elif c.target == "json":
            c.output.write_text(
                json.dumps({"pages": content}, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        elif c.target == "xlsx":
            from .tables import write_rows

            count = max(len(row) for row in table)
            write_rows(
                c,
                ["Page"] + [f"Column {n}" for n in range(1, count)],
                (r + [None] * (count - len(r)) for r in table),
            )
        elif c.target in TEXT:
            documents.write_text(c, "\n\n".join(content))
