"""Raster conversion, camera development, static SVG rendering and page assembly."""

from __future__ import annotations

import io
import re
import zipfile

from ..detect import configure_pillow, open_raster
from ..domain import Context, Field, Problem, Route, page_indices
from ..safety import MAX_FRAMES, check_pixels, check_size, check_zip, part_bytes

ENGINES = {"image", "assemble", "image-pdf", "comic"}
PICTURES = {"image", "camera", "comic", "codec-image"}
FORMATS = {
    "png": "PNG",
    "jpg": "JPEG",
    "webp": "WEBP",
    "avif": "AVIF",
    "heic": "HEIF",
    "tiff": "TIFF",
    "bmp": "BMP",
    "gif": "GIF",
    "ico": "ICO",
    "icns": "ICNS",
    "jp2": "JPEG2000",
    "tga": "TGA",
    "dds": "DDS",
    "qoi": "QOI",
    "ppm": "PPM",
    "pgm": "PPM",
    "pbm": "PPM",
    "pcx": "PCX",
    "sgi": "SGI",
    "xbm": "XBM",
    "apng": "PNG",
    "dib": "DIB",
    "im": "IM",
    "msp": "MSP",
}
SEQUENCE = {"gif", "webp", "apng", "tiff"}
LOSSY = {"jpg", "heic", "avif", "webp"}
OPAQUE = {"jpg", "bmp", "pcx", "dib", "ppm", "pgm", "pbm", "msp", "xbm"}
PANELS = {
    "pdf": "Multipage PDF",
    "cbz": "Comic book",
    "tiff": "Multipage TIFF",
    "gif": "Animated GIF",
    "webp": "Animated WebP",
    "apng": "Animated PNG",
}


def routes(info, tools):
    if info.kind not in PICTURES:
        return
    if info.fmt == "svg" and not tools.get("resvg_py"):
        return
    if info.kind == "comic":
        if info.fmt == "cbr":
            yield Route(
                "comic",
                "cbz",
                "Comic book · ZIP with PNG pages",
                "Ebook",
                "Renders selected pictures in filename order. Non-image entries are omitted.",
            )
        yield Route("comic", "pdf", "Comic book to PDF", "Document", "Pages are sorted by filename.")
        yield Route("comic", "tiff", "Multipage TIFF", "Image")
        return
    for ext, fmt in FORMATS.items():
        if info.kind == "codec-image" and ext in {"png", "tiff", "jpg", "webp"}:
            continue
        if fmt not in tools["image_out"] or (ext == "apng" and info.details.get("frames", 1) < 2):
            continue
        label = {
            "jpg": "JPEG",
            "jp2": "JPEG 2000",
            "ico": "Windows icon",
            "icns": "macOS icon",
            "heic": "HEIC",
            "pgm": "Portable graymap",
            "pbm": "Portable bitmap",
            "apng": "Animated PNG",
        }.get(ext, ext.upper())
        notes = (
            ["Renders one frame at 8 bits per channel."] if info.kind in {"codec-image", "camera"} else []
        )
        if ext in LOSSY:
            notes.append("Lossy compression by default.")
        if ext in OPAQUE:
            notes.append("Transparency is flattened.")
        if ext in {"ico", "icns"}:
            notes.append("Scaled to square icon sizes with transparent padding.")
        if ext not in SEQUENCE and info.details.get("frames", 1) > 1:
            notes.append("Only the selected frame is exported.")
        if info.fmt == "svg":
            notes.append("Rasterizes vector shapes.")
        yield Route("image", ext, label, "Image", " ".join(notes))
    yield Route(
        "image-pdf",
        "pdf",
        "PDF · preserve appearance",
        "Document",
        "Renders each frame as a page. For selectable text, choose searchable PDF.",
    )


def combine(files, tools):
    if all(f.kind in ("image", "camera", "codec-image") for f in files):
        for ext, title in PANELS.items():
            if ext in ("pdf", "cbz") or FORMATS[ext] in tools["image_out"]:
                yield Route(
                    "assemble", ext, title, "Combine", "Uses the first frame of each file in queue order."
                )


def fields(info, route, tools):
    ext = route.target
    if info.kind == "camera" and route.engine in {"image", "image-pdf"}:
        from .camera import fields as development_fields

        yield from development_fields()
    if route.engine == "image" and info.details.get("frames", 1) > 1:
        if ext in SEQUENCE:
            yield Field("pages", "Frames", "", hint="All, or a range like 1, 3-6")
        else:
            yield Field("frame", "Frame", 1, bounds=(1, info.details["frames"]))
    if (
        route.engine in {"comic", "image-pdf"}
        and max(info.details.get("pages", 1), info.details.get("frames", 1)) > 1
    ):
        yield Field("pages", "Pages", "", hint="All, or a range like 1, 3-6")
    if ext in LOSSY:
        yield Field("quality", "Quality", 90, bounds=(1, 100))
        if ext == "webp":
            yield Field("lossless", "Lossless compression", False)
    if ext == "png":
        yield Field(
            "compression",
            "Compression level",
            6,
            bounds=(0, 9),
            hint="Higher saves space but takes longer",
        )
    if ext == "tiff":
        yield Field(
            "compression",
            "Compression",
            "tiff_deflate",
            [("tiff_deflate", "Deflate"), ("tiff_lzw", "LZW"), ("raw", "None")],
        )
    if ext == "pdf":
        yield Field("dpi", "Resolution (dpi)", 150, bounds=(36, 1200), hint="Controls physical page size")
    if ext in {"gif", "webp", "apng"} and (
        route.engine == "assemble" or info.details.get("frames", 1) > 1
    ):
        yield Field(
            "delay",
            "Frame delay (ms)",
            500 if route.engine == "assemble" else 0,
            bounds=(0, 60000),
            hint="0 keeps original timing",
        )
        yield Field("loop", "Repeat count", 0, bounds=(0, 65535), hint="0 loops continuously")
    if ext not in {"ico", "icns"}:
        yield Field(
            "width",
            "Width (px)",
            0,
            bounds=(0, 50000),
            hint="0 for automatic",
            section="Size and appearance",
        )
        yield Field(
            "height",
            "Height (px)",
            0,
            bounds=(0, 50000),
            hint="0 for automatic",
            section="Size and appearance",
        )
        yield Field(
            "fit",
            "Sizing",
            "fit",
            [("fit", "Fit inside"), ("fill", "Crop to fill"), ("stretch", "Stretch")],
            hint="Applies when both dimensions are set",
            section="Size and appearance",
        )
    yield Field(
        "rotate", "Rotate", 0, [(n, f"{n}°") for n in (0, 90, 180, 270)], section="Size and appearance"
    )
    yield Field("grayscale", "Grayscale", False, section="Size and appearance")
    if ext in OPAQUE or ext == "pdf":
        yield Field(
            "background",
            "Background",
            "#ffffff",
            hint="Hex color such as #ffffff",
            section="Size and appearance",
        )
    if (
        ext in {"jpg", "png", "webp", "tiff", "avif", "heic"}
        and route.engine == "image"
        and info.kind == "image"
    ):
        yield Field("metadata", "Keep compatible EXIF (may include location)", False, section="Metadata")
        yield Field("profile", "Keep compatible ICC color profile", True, section="Metadata")


def render_svg(file, width=0, height=0):
    import resvg_py
    from defusedxml import ElementTree as ET

    Image = configure_pillow()
    check_size(file, 8 << 20)
    data = file.read_bytes()
    root = ET.fromstring(data, forbid_dtd=True)
    for elem in root.iter():
        if elem.tag.split("}")[-1].lower() in {
            "script",
            "foreignobject",
            "image",
            "feimage",
            "iframe",
            "audio",
            "video",
        }:
            raise Problem("Only self-contained, static vector drawings can be rendered.", "unsafe")
        for key, val in elem.attrib.items():
            key = key.split("}")[-1].lower()
            if key.startswith("on") or (
                key in {"href", "src", "base"} and not val.strip().startswith("#")
            ):
                raise Problem("SVG external references or event handlers are disabled.", "unsafe")
    text = ET.tostring(root, encoding="unicode")
    # Only fragment references in local styles are safe. Strip those before
    # looking for any remaining URLs, escapes, comments or imports.
    internal = r"""url\s*\(\s*(['"]?)#[\w.:-]+\1\s*\)"""
    if re.search(r"@import|url\s*\(|\\|/\*", re.sub(internal, "", text, flags=re.I), re.I):
        raise Problem("External SVG styles are disabled.", "unsafe")
    view = root.get("viewBox", "").replace(",", " ").split()
    natural = [
        int(float(view[i])) if len(view) == 4 else fallback for i, fallback in ((2, 300), (3, 150))
    ]
    for i, tag in enumerate(("width", "height")):
        raw = root.get(tag, "")
        if m := re.fullmatch(r"(\d+(?:\.\d+)?)(?:px)?", raw):
            natural[i] = int(float(m[1]))
    check_pixels(*natural)
    if width or height:
        check_pixels(
            width or round(height * natural[0] / natural[1]),
            height or round(width * natural[1] / natural[0]),
        )
    png = resvg_py.svg_to_bytes(svg_string=text, width=width or None, height=height or None)
    with Image.open(io.BytesIO(png)) as rendered:
        check_pixels(*rendered.size)
        return rendered.copy()


def natural_key(name):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", name)]


def comic_image(source, page):
    from PIL import Image, ImageOps

    try:
        with open_raster(source) as image:
            return ImageOps.exif_transpose(image)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Problem(f"Comic page {page} exceeds the pixel budget.", "limit") from exc
    except (OSError, EOFError, SyntaxError, ValueError) as exc:
        raise Problem(
            f"Comic page {page} is damaged or uses an unsupported picture format.", "corrupt"
        ) from exc


def pages(info, selection="", size=(0, 0), *, tools=None, settings=None):
    """Yield detached, oriented pages. Keep a single decoder open while iterating."""
    from PIL import ImageOps

    if info.kind == "codec-image":
        from .stills import rendered

        yield rendered(info, tools)
    elif info.kind == "camera":
        from .camera import develop

        Image = configure_pillow()
        yield Image.fromarray(develop(info, settings))
    elif info.fmt == "svg":
        yield render_svg(info.file, *size)
    elif info.fmt == "cbr":
        from ..native_archive import comic_pages

        yield from comic_pages(info, selection)
    elif info.kind == "comic":
        from ..detect import RASTER

        with zipfile.ZipFile(info.file) as z:
            names = sorted(
                (
                    x.filename
                    for x in check_zip(z, package=True)
                    if x.filename.rsplit(".", 1)[-1].lower() in RASTER
                ),
                key=natural_key,
            )
            for i in page_indices(selection, len(names)):
                yield comic_image(io.BytesIO(part_bytes(z, names[i], 128 << 20)), i + 1)
    else:
        with open_raster(info.file) as im:
            for i in page_indices(selection, getattr(im, "n_frames", 1)):
                im.seek(i)
                check_pixels(*im.size)
                yield ImageOps.exif_transpose(im)


def first_image(info, tools=None):
    return next(pages(info, "1", tools=tools))


def display_depth(im):
    if im.mode.startswith("I;16"):
        # Plain conversion saturates all grayscale samples above 255.
        return im.convert("I").point(lambda value: (value + 128) / 257).convert("L")
    return im


def rgb_flat(im, color="#ffffff"):
    Image = configure_pillow()
    if not re.fullmatch("#[a-fA-F0-9]{6}", color):
        raise Problem("Use a six-digit hex background color such as #ffffff.", "settings")
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        rgba = im.convert("RGBA")
        out = Image.new("RGB", im.size, color)
        out.paste(rgba, mask=rgba.getchannel("A"))
        return out
    return display_depth(im).convert("RGB")


def transform(im, s, ext):
    from PIL import ImageOps

    Image = configure_pillow()
    if s.get("grayscale") or ext not in {"png", "tiff", "jp2"}:
        im = display_depth(im)
    if im.mode == "P" and (ext != "gif" or s.get("width") or s.get("height")):
        im = im.convert("RGBA" if "transparency" in im.info else "RGB")
    if s.get("rotate"):
        im = im.rotate(-s["rotate"], expand=True)
    w, h = s.get("width", 0), s.get("height", 0)
    if w or h:
        w = w or max(1, round(im.width * h / im.height))
        h = h or max(1, round(im.height * w / im.width))
        check_pixels(w, h)
        if s.get("fit") == "stretch":
            im = im.resize((w, h), Image.Resampling.LANCZOS)
        elif s.get("fit") == "fill":
            im = ImageOps.fit(im, (w, h), Image.Resampling.LANCZOS)
        else:
            im = ImageOps.contain(im, (w, h), Image.Resampling.LANCZOS)
    if ext in OPAQUE or ext == "pdf":
        im = rgb_flat(im, s.get("background", "#ffffff"))
    if s.get("grayscale") or ext in {"pgm", "pbm", "xbm", "msp"}:
        im = im.convert("LA" if "A" in im.getbands() else "L")
    if ext in {"pbm", "xbm", "msp"}:
        im = im.convert("1")
    if ext in {"ico", "icns"}:
        side = 256 if ext == "ico" else 1024
        im = ImageOps.pad(im.convert("RGBA"), (side, side), Image.Resampling.LANCZOS, color=(0, 0, 0, 0))
    elif (
        ext in {"qoi", "dds", "sgi", "heic", "avif", "webp", "im"} or im.mode == "CMYK" and ext != "tiff"
    ):
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    if ext == "ppm":
        im = im.convert("RGB")
    return im


def save_sequence(c: Context, source):
    from PIL import ImageOps

    ext = c.target
    settings = c.settings
    frames, durations = [], []
    total_pixels = 0
    kwargs = {}
    for idx, im in enumerate(source):
        if idx == 0:
            if settings.get("metadata") and im.info.get("exif"):
                kwargs["exif"] = im.getexif().tobytes()
            if settings.get("profile") and im.info.get("icc_profile") and not settings.get("grayscale"):
                kwargs["icc_profile"] = im.info["icc_profile"]
        durations.append(settings.get("delay") or im.info.get("duration", 100) or 100)
        if ext in {"gif", "webp", "apng"} and frames and im.size != frames[0].size:
            im = ImageOps.pad(im.convert("RGBA"), frames[0].size, color=(0, 0, 0, 0))
            c.warn("Different image sizes were fitted to the first frame.")
        total_pixels += im.width * im.height
        if total_pixels > 280_000_000 or idx >= MAX_FRAMES:
            raise Problem(
                "Image sequence exceeds the in-memory budget. Reduce size or frame count.", "limit"
            )
        # Pillow can silently reuse input metadata in certain encoders.
        for name in ("exif", "icc_profile", "xmp", "comment", "photoshop", "raw_exif"):
            im.info.pop(name, None)
        frames.append(im)
    if not frames:
        raise Problem("No pages could be read.", "empty")
    if ext in LOSSY:
        kwargs.update(quality=settings.get("quality", 90))
        if ext == "webp":
            kwargs["lossless"] = settings.get("lossless", False)
        if ext == "jpg":
            kwargs["optimize"] = True
    elif ext == "png":
        kwargs["compress_level"] = settings.get("compression", 6)
    elif ext == "tiff":
        kwargs["compression"] = settings.get("compression", "tiff_deflate")
    if len(frames) > 1:
        kwargs.update(save_all=True, append_images=frames[1:])
        if ext != "tiff":
            kwargs.update(duration=durations, loop=settings.get("loop", 0))
    elif ext == "apng":
        raise Problem("Animated PNG needs two or more frames.", "settings")
    c.metrics.update(width=frames[0].width, height=frames[0].height, source_frames=len(frames))
    c.report(0.68, f"Writing {ext.upper()}")
    frames[0].save(c.output, format=FORMATS[ext], **kwargs)


def execute(c: Context):
    from .pdf import image_pdf

    s = c.settings
    selection = str(s.get("frame") or s.get("pages", ""))
    if len(c.files) > 1:
        source = (first_image(info, c.tools) for info in c.files)
        count = len(c.files)
    else:
        source = pages(
            c.info, selection, (s.get("width", 0), s.get("height", 0)), tools=c.tools, settings=s
        )
        count = c.info.details.get("pages") or c.info.details.get("frames") or 1

    def processed():
        for i, im in enumerate(source):
            c.report((i + 0.2) / count * 0.65, f"Preparing image {i + 1}")
            yield transform(im, s, c.target)

    if c.target == "pdf":
        return image_pdf(c, processed(), s["dpi"])
    if c.target == "cbz":
        with zipfile.ZipFile(c.output, "w") as z:
            for idx, frame in enumerate(processed()):
                with z.open(f"page-{idx + 1:05d}.png", "w") as item:
                    frame.save(item, "PNG")
        return
    save_sequence(c, processed())
