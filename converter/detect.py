"""Identify content before building routes. Parsers operate in worker processes."""

from __future__ import annotations

import codecs
import json
import math
import re
import warnings
import zipfile
from pathlib import Path

from .discovery import media_input, tracker_args
from .domain import Info, Problem
from .process import run
from .safety import MAX_FRAMES, MAX_PIXELS, check_pixels, check_zip, local_file, part_bytes

RAW = set(
    "arw cr2 cr3 dng nef nrw orf rw2 raf pef srw kdc mrw raw x3f 3fr mos mef dcr erf iiq rwl".split()
)
RASTER = set(
    "jpeg jpg jpe jfif gif png bmp webp tga tiff tif ico ppm pbm pgm pnm dds avif heic heif "
    "qoi pcx psd jp2 j2k im icns xbm xpm apng cur dcx fit fits flc fli icb sgi blp msp dds".split()
)
MEDIA = set(
    "mp3 wav wave ogg oga opus flac aac ac3 eac3 m4a m4b wma mp2 amr awb dts thd truehd ape wv au snd "
    "caf aiff aif aifc voc tta tak mpc mka ra rm dsf dff gsm spx mod xm s3m it mp4 mkv mov avi "
    "webm wmv flv mpeg mpg m4v 3gp 3g2 ts mts m2ts vob asf rmvb ogv mxf f4v divx dvr-ms wtv bik smk "
    "mvi mjpeg h264 hevc h265 vvc jxl exr hdr dpx jls pfm y4m mk3d mks m2v".split()
)
TEXT_DOCS = set(
    "md markdown mdx rst org textile tex latex adoc asciidoc typ wiki mediawiki man muse "
    "djot t2t dokuwiki jira pod haddock opml ris bib bibtex biblatex".split()
)
TEXT_DATA = set("csv tsv json jsonl ndjson yaml yml toml xml".split())
CAPTIONS = set("srt vtt ass ssa lrc sbv smi ttml dfxp sub mpl2".split())
ALIAS = {
    "jpg": "jpeg",
    "tif": "tiff",
    "heic": "heif",
    "apng": "png",
    "yml": "yaml",
    "mdx": "md",
    "markdown": "md",
    "ndjson": "jsonl",
    "htm": "html",
    "xhtml": "html",
    "wave": "wav",
    "aif": "aiff",
    "latex": "tex",
    "asciidoc": "adoc",
    "mediawiki": "wiki",
}
CODECS = [
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "utf-16-le",
    "utf-16-be",
    "utf-32",
    "cp1252",
    "iso-8859-1",
    "cp1251",
    "cp1256",
    "cp437",
    "shift_jis",
    "gb18030",
    "big5",
    "euc-kr",
]


def pdf_info(file: Path) -> dict:
    import pypdfium2 as pdf

    try:
        with pdf.PdfDocument(file) as doc:
            if not len(doc):
                raise Problem("This PDF has no pages.", "invalid")
            if len(doc) > 100000:
                raise Problem("PDF page count exceeds the safety budget.", "limit")
            page = doc[0]
            w, h = page.get_size()
            text = page.get_textpage().get_text_bounded()[:600]
            page.close()
            return {
                "pages": len(doc),
                "page_points": [round(w), round(h)],
                "excerpt": text,
                "attachments": max(0, doc.count_attachments()),
            }
    except pdf.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise Problem("This PDF is encrypted. Supply an unlocked copy.", "encrypted") from exc
        raise Problem("The PDF is corrupt or unreadable.", "corrupt", str(exc)) from exc


def inspect_package(file: Path):
    try:
        with zipfile.ZipFile(file) as z:
            entries = check_zip(z)
            names = {e.filename for e in entries}
            info = {"entries": len(entries), "expanded": sum(e.file_size for e in entries)}
            scripts = any(
                n.lower().startswith(("basic/", "scripts/", "macros/"))
                or n.lower().endswith(("vbaproject.bin", "vbadata.xml"))
                for n in names
            )
            if "META-INF/encryption.xml" in names:
                raise Problem("This ebook includes encrypted or obfuscated resources.", "protected")
            if "mimetype" in names:
                mime = part_bytes(z, "mimetype", 1024).decode("ascii", "replace").strip()
                if mime == "application/hwp+zip":
                    from .engines import hwpx

                    return "document", "hwpx", {**info, "macros": scripts, **hwpx.inspect(z)}
                if mime == "application/epub+zip":
                    return "ebook", "epub", info
                if mime.startswith("application/vnd.sun.xml."):
                    result = {
                        "writer": ("document", "sxw"),
                        "writer.template": ("document", "stw"),
                        "calc": ("table", "sxc"),
                        "impress": ("slides", "sxi"),
                        "draw": ("drawing", "sxd"),
                    }.get(mime.removeprefix("application/vnd.sun.xml."))
                    if result:
                        return *result, {**info, "macros": scripts}
                if mime.startswith("application/vnd.oasis.opendocument."):
                    if "META-INF/manifest.xml" in names and b"encryption-data" in part_bytes(
                        z, "META-INF/manifest.xml"
                    ):
                        raise Problem("Encrypted OpenDocument package.", "encrypted")
                    result = {
                        "text": ("document", "odt"),
                        "text-template": ("document", "ott"),
                        "spreadsheet": ("table", "ods"),
                        "presentation": ("slides", "odp"),
                        "graphics": ("drawing", "odg"),
                        "graphics-template": ("drawing", "otg"),
                        "spreadsheet-template": ("table", "ots"),
                        "presentation-template": ("slides", "otp"),
                    }.get(mime.split(".")[-1])
                    if result:
                        return *result, {**info, "macros": scripts}
            if "[Content_Types].xml" in names:
                types = part_bytes(z, "[Content_Types].xml", 4 << 20).lower()
                if b"<!doctype" in types or b"<!entity" in types:
                    raise Problem("Active XML declarations are disabled.", "unsafe")
                if b"fixeddocumentsequence+xml" in types or any(
                    n.lower().endswith(".fdseq") for n in names
                ):
                    from .engines import xps

                    fmt, details = xps.inspect(z)
                    return "fixed", fmt, {**info, **details}
                macro = b"macroenabled" in types or scripts
                for key, kind, fmt in (
                    ("word/document.xml", "document", "docx"),
                    ("xl/workbook.xml", "table", "xlsx"),
                    ("xl/workbook.bin", "table", "xlsb"),
                    ("ppt/presentation.xml", "slides", "pptx"),
                ):
                    if key in names:
                        for base, signature, variant in (
                            ("docx", b"wordprocessingml.template.main", "dotx"),
                            ("xlsx", b"spreadsheetml.template.main", "xltx"),
                            ("pptx", b"presentationml.template.main", "potx"),
                            ("pptx", b"presentationml.slideshow.main", "ppsx"),
                        ):
                            if fmt == base and signature in types:
                                fmt = variant
                        if macro and fmt != "xlsb":
                            fmt = fmt[:-1] + "m"
                        info["macros"] = macro
                        if kind == "slides":
                            info["pages"] = sum(
                                bool(re.match(r"ppt/slides/slide\d+\.xml$", n)) for n in names
                            )
                        return kind, fmt, info
            if "Index/Document.iwa" in names:
                ext = file.suffix[1:].lower()
                if any(re.match(r"Index/(?:Master)?Slide(?:-\d+)?\.iwa$", n) for n in names):
                    ext = "key"
                if ext not in ("key", "pages", "numbers"):
                    ext = "iwork"
                return "iwork", ext, info
            pictures = [n for n in names if n.rsplit(".", 1)[-1].lower() in RASTER]
            if pictures and (file.suffix.lower() == ".cbz" or len(pictures) == len(names)):
                info["pages"] = len(pictures)
                return "comic", "cbz", info
            return "archive", "zip", info
    except zipfile.BadZipFile as exc:
        raise Problem("The ZIP or document package is damaged.", "corrupt", str(exc)) from exc


def ole_info(file: Path):
    import olefile

    try:
        with olefile.OleFileIO(file) as doc:
            if doc.exists("EncryptedPackage") or doc.exists("EncryptionInfo"):
                raise Problem("Encrypted Office document. Supply an unlocked copy.", "encrypted")
            for key, kind, fmt in (
                ("WordDocument", "document", "doc"),
                ("PowerPoint Document", "slides", "ppt"),
                ("Workbook", "table", "xls"),
                ("Book", "table", "xls"),
                ("StarWriterDocument", "document", "sdw"),
                ("StarCalcDocument", "table", "sdc"),
                ("StarImpressDocument", "slides", "sdd"),
                ("__properties_version1.0", "mail", "msg"),
            ):
                if doc.exists(key):
                    scripts = any(
                        part.upper() in {"VBA", "_VBA_PROJECT_CUR", "MACROS", "BASIC"}
                        for stream in doc.listdir()
                        for part in stream
                    )
                    details = {"macros": scripts}
                    if fmt == "msg":
                        from .engines.attachments import msg_entries

                        data, other = msg_entries(doc)
                        details.update(attachments=len(data), other_attachments=other)
                    return kind, fmt, details
    except OSError as exc:
        raise Problem("Corrupt compound document.", "corrupt") from exc
    raise Problem("Unknown OLE compound document.", "unsupported")


def configure_pillow():
    from PIL import Image

    try:
        import pillow_heif

        if "HEIF" not in Image.OPEN:
            pillow_heif.register_heif_opener()
    except ImportError:
        pass
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    warnings.filterwarnings("error", category=Image.DecompressionBombWarning)
    Image.init()
    return Image


def open_raster(file):
    Image = configure_pillow()
    allowed = [
        fmt
        for fmt in Image.OPEN
        if fmt not in {"EPS", "WMF", "IPTC", "MPEG", "PDF", "HDF5", "GRIB", "BUFR"}
    ]
    img = Image.open(file, formats=allowed)
    check_pixels(*img.size)
    return img


def raster_info(file: Path, suffix: str):
    from PIL import Image, UnidentifiedImageError

    try:
        with open_raster(file) as im:
            n = getattr(im, "n_frames", 1)
            if n > MAX_FRAMES:
                raise Problem("Too many frames in one image.", "limit")
            fmt = im.format.lower()
            if fmt == "ppm":
                with file.open("rb") as stream:
                    fmt = {b"P1": "pbm", b"P4": "pbm", b"P2": "pgm", b"P5": "pgm"}.get(
                        stream.read(2), fmt
                    )
            details = dict(
                width=im.width,
                height=im.height,
                mode=im.mode,
                frames=n,
                exif=bool(im.info.get("exif")),
                icc=bool(im.info.get("icc_profile")),
            )
            if fmt == "tiff":
                if im.tag_v2.get(258) in ((16,), (16, 16, 16), (16, 16, 16, 16)) and im.mode in {
                    "RGB",
                    "RGBA",
                    "I;16",
                    "I;16B",
                }:
                    details["precision"] = 16
                if im.tag_v2.get(274, 1) != 1:
                    details["exif"] = True
            return "image", fmt, details
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise Problem("This image exceeds the pixel budget.", "limit", str(exc)) from exc
    except UnidentifiedImageError:
        return None
    except (OSError, SyntaxError, ValueError, EOFError) as exc:
        if suffix in RASTER:
            raise Problem("This image appears truncated or damaged.", "corrupt", str(exc)) from exc
    return None


def decode_sample(head: bytes, suffix=""):
    if not head:
        return None
    encoding = ""
    for sig, name in (
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    ):
        if head.startswith(sig):
            encoding = name
            break
    if not encoding and b"\x00" in head:
        if len(head) > 4 and head[1::2].count(0) > len(head) * 0.32:
            encoding = "utf-16-le"
        elif len(head) > 4 and head[::2].count(0) > len(head) * 0.32:
            encoding = "utf-16-be"
        else:
            return None
    legacy = head.startswith((b"ID;", b"TABLE\r", b"TABLE\n"))
    guessed = False
    try:
        encoding = encoding or "utf-8"
        value = codecs.getincrementaldecoder(encoding)().decode(head, final=False)
    except UnicodeError:
        if b"\0" in head:
            return None
        from charset_normalizer import from_bytes

        best = None if legacy else from_bytes(head, cp_isolation=CODECS).best()
        encoding = best.encoding if best else "cp1252"
        guessed = True
        try:
            value = codecs.getincrementaldecoder(encoding)().decode(head, final=False)
        except UnicodeError:
            return None
    allowed = "\n\r\t\f\x1b" if value.startswith("ID;") else "\n\r\t\f"
    if not value or sum(ord(c) < 32 and c not in allowed for c in value) > len(value) * 0.005:
        return None
    return value, encoding, guessed


def text_format(text, suffix):
    clean = text.lstrip()
    low = clean[:4000].lower()
    if low.startswith(("#extm3u", "ffconcat version", "[playlist]", "<mpd ")):
        raise Problem("Playlists and scripts with external references are disabled.", "protected")
    if re.match(r"^TABLE[ \t]*[\r\n]+[ \t]*\d+[ \t]*,[ \t]*\d+[ \t]*[\r\n]", clean) and re.search(
        r"[\r\n](VECTORS|TUPLES|DATA)[ \t]*[\r\n]", clean[:65536]
    ):
        return "table", "dif"
    if re.match(r"^ID(?:;[PN][^\r\n]*)?[\r\n]", clean) and re.search(
        r'[\r\n](?:[BCF];[XY]\d+|C;[EK](?:["#=+\-0-9]|TRUE|FALSE)|P;P|O;E\b|F;P\d+)', clean[:65536]
    ):
        return "table", "slk"
    if re.search(r"<svg(?:\s|>)", low) and not re.search(r"<html", low):
        return "image", "svg"
    if low.startswith("{\\rtf"):
        return "document", "rtf"
    if re.match(r'^\{\s*"schema"\s*:\s*"universal-transcript/1"', low):
        return "transcript", "json"
    if clean.startswith("Scenarist_SCC V1.0"):
        return "subtitle", "scc"
    if re.search(r"^webvtt\b", low):
        return "subtitle", "vtt"
    if re.search(r"\d+:\d\d:\d\d[,\.]\d+\s*-->", low):
        return "subtitle", "srt"
    if low.startswith("[script info]"):
        return "subtitle", ("ssa" if "v4 styles]" in low else "ass")
    if suffix in CAPTIONS:
        return "subtitle", suffix
    if low.startswith("from ") and re.search(r"(?im)^(subject|from|date):", text[:8192]):
        return "mail", "mbox"
    if (
        suffix == "eml" or re.search(r"(?im)^(?:mime-version|message-id|received):", text[:8192])
    ) and re.search(r"(?im)^(from|subject|content-type):", text[:8192]):
        return "mail", "eml"
    if re.search(r"<fictionbook\b", low):
        return "ebook", "fb2"
    if re.search(r"<abiword(?:\s|>)", low) and ("abisource.com" in low or "<!doctype abiword" in low):
        return "document", "abw"
    if re.search(r"<opml\b", low):
        return "document", "opml"
    if re.search(r"(?:<!doctype\s+html|<html\b)", low) or suffix == "html":
        return "document", "html"
    if suffix == "ipynb" or (low.startswith("{") and '"cells"' in low and '"nbformat"' in text):
        return "document", "ipynb"
    if low.startswith(("<?xml", "<!doctype")) or suffix == "xml":
        if "docbook" in low:
            return "document", "docbook"
        return "data", "xml"
    if suffix in {"jsonl", "yaml", "toml"}:
        return "data", suffix
    if low.startswith(("{", "[")) and (suffix == "json" or re.match(r'[\{\[]\s*["\{\[\]\}\d-]', low)):
        if re.search(r"}\s*\r?\n\s*{", text[:4096]):
            return "data", "jsonl"
        return "data", "json"
    if suffix in TEXT_DATA:
        return ("table" if suffix in {"csv", "tsv"} else "data"), suffix
    if suffix in TEXT_DOCS:
        return "document", suffix
    if re.search(r"(?m)^#{1,6} .+", text[:4096]):
        return "document", "md"
    lines = clean.splitlines()[:5]
    if len(lines) >= 2 and (not suffix or suffix not in {"txt", "log", "nfo"}):
        for delimiter, fmt in (("\t", "tsv"), (",", "csv")):
            if lines[0].count(delimiter) and len({line.count(delimiter) for line in lines}) == 1:
                return "table", fmt
    return "text", "txt"


def probe(file, tools, extra=(), timeout=35) -> dict:
    if not tools.get("ffprobe"):
        raise Problem("FFprobe is unavailable. Install the FFmpeg tools.", "dependency")
    result = run(
        [
            tools["ffprobe"],
            "-v",
            "error",
            "-of",
            "json",
            "-show_entries",
            "format=format_name,duration,bit_rate:format_tags=major_brand,title,artist,album:"
            "stream=index,codec_type,codec_name,width,height,sample_rate,channels,channel_layout,"
            "duration,pix_fmt,avg_frame_rate,color_space,color_transfer,color_range,color_primaries,"
            "bits_per_sample,bits_per_raw_sample,nb_frames:stream_disposition=attached_pic:"
            "stream_tags=language,title,rotate,filename,mimetype:"
            "chapter=id,start_time,end_time:chapter_tags=title",
            *media_input(tools, file, extra),
        ],
        timeout=timeout,
    )
    doc = json.loads(result)
    streams = []
    if len(doc.get("streams", [])) > 256:
        raise Problem("Too many media streams.", "limit")
    for item in doc.get("streams", []):
        item["type"] = item.pop("codec_type", "data")
        if item.get("disposition", {}).get("attached_pic"):
            item["type"] = "cover"
        if item["type"] == "video" and item.get("width"):
            check_pixels(item["width"], item["height"])
        item["codec"] = item.pop("codec_name", "unknown")
        streams.append(item)
    fmt = doc.get("format", {})
    try:
        duration = float(
            fmt.get("duration") or max((float(s.get("duration", 0)) for s in streams), default=0)
        )
        duration = duration if 0 < duration < 1e9 and math.isfinite(duration) else 0
    except ValueError:
        duration = 0
    return dict(
        streams=streams,
        chapters=doc.get("chapters", []),
        container=fmt.get("format_name", ""),
        duration=duration,
        bitrate=fmt.get("bit_rate"),
        tags=fmt.get("tags", {}),
    )


def tiff_identity(file, head):
    """Read at most 64 KiB of IFD0, which may be stored after the image data."""
    if not head.startswith((b"II*\0", b"MM\0*")):
        return "", False
    order = "little" if head[:2] == b"II" else "big"
    offset = int.from_bytes(head[4:8], order)
    if not 8 <= offset <= file.stat().st_size - 2:
        return "", False
    if offset >= len(head) - 2 or offset + 2 + 12 * int.from_bytes(
        head[offset : offset + 2], order
    ) > len(head):
        with file.open("rb") as stream:
            stream.seek(offset)
            directory = stream.read(65536)
    else:
        directory = head[offset:]
    count = int.from_bytes(directory[:2], order)
    tags = {}
    for pos in range(2, min(2 + count * 12, len(directory) - 11), 12):
        tag = int.from_bytes(directory[pos : pos + 2], order)
        kind = int.from_bytes(directory[pos + 2 : pos + 4], order)
        length = int.from_bytes(directory[pos + 4 : pos + 8], order)
        value = directory[pos + 8 : pos + 12]
        if tag == 50706 and kind == 1 and length == 4:
            return ".".join(map(str, value)), False
        tags[tag] = int.from_bytes(value[:2], order) if kind == 3 and length == 1 else None
    # Some RGB TIFFs pass LibRaw's initial header check. A normal display
    # image without a SubIFD, CFA or Canon Raw extension is already developed.
    plain = (
        len(tags) == count
        and tags.get(262) in {0, 1, 2, 3, 5, 6, 8}
        and not {330, 33421, 33422, 50710}.intersection(tags)
        and head[8:10] != b"CR"
    )
    return "", plain


def tracker_format(head):
    if head.startswith(b"Extended Module: ") and head[37:38] == b"\x1a":
        return "xm"
    if head.startswith(b"IMPM"):
        return "it"
    if head[44:48] == b"SCRM" and head[29:30] == b"\x10":
        return "s3m"
    signature = head[1080:1084]
    if signature in {b"M.K.", b"M!K!", b"M&K!", b"FLT4", b"FLT8", b"N.T."} or re.fullmatch(
        rb"[1-9]CHN|[1-9][0-9]CH", signature
    ):
        return "mod"
    return ""


def media_info(file, tools, suffix, head):
    result = probe(file, tools)
    formats = result["container"].split(",")
    streams = result["streams"]
    kind = next((k for k in ("video", "audio", "subtitle") if any(s["type"] == k for s in streams)), "")
    if not kind:
        raise Problem("No readable audio, video or subtitle stream was found.", "codec")
    fmt = formats[0]
    if kind == "subtitle":
        from .engines import subpictures

        if any(s["codec"] in subpictures.CODECS for s in streams):
            if not subpictures.reader(result):
                if fmt == "mpeg" and suffix == "sub":
                    raise Problem("Keep the matching IDX beside the VobSub SUB file.", "missing")
                raise Problem("This container's subtitle pictures are unsupported.", "feature")
            kind = "bitmap-subtitle"
    if "mov" in formats:
        brand = result["tags"].get("major_brand", "").strip().lower()
        fmt = (
            "mov"
            if brand == "qt"
            else "3gp"
            if brand.startswith("3g")
            else ("m4a" if kind == "audio" else "mp4")
        )
    elif "matroska" in formats:
        fmt = "webm" if b"webm" in head[:200] else ("mka" if kind == "audio" else "mkv")
    elif fmt in ("libopenmpt", "libmodplug"):
        if fmt == "libopenmpt":
            # Default auto playback may silently omit later songs.
            result = probe(file, tools, tracker_args(fmt))
        fmt = tracker_format(head) or "tracker"
    elif fmt == "ogg" and any(s["codec"] == "opus" for s in streams):
        fmt = "opus"
    elif fmt == "ogg" and any(s["codec"] == "speex" for s in streams):
        fmt = "spx"
    elif fmt == "mp3" and any(s["codec"] == "mp2" for s in streams):
        fmt = "mp2"
    elif fmt == "asf":
        fmt = "wmv" if kind == "video" else "wma"
    elif fmt == "mpegts":
        fmt = "ts"
    if kind == "video":
        v = next(s for s in streams if s["type"] == "video")
        result.update(width=v.get("width"), height=v.get("height"))
        if fmt.endswith("_pipe") or fmt == "fits":
            check_pixels(int(v.get("width") or 0), int(v.get("height") or 0))
            actual = fmt.removesuffix("_pipe")
            return "codec-image", {"jpegxl": "jxl", "jpegls": "jls"}.get(actual, actual), result
    return kind, fmt, result


def detect(path, tools) -> Info:
    file = local_file(path)
    stat = file.stat()
    if stat.st_size == 0:
        raise Problem("This file is empty.", "invalid")
    suffix = file.suffix.lower()[1:]
    suffix = ALIAS.get(suffix, suffix)
    notes = []

    def found(kind, fmt, details=None, evidence="File signature"):
        if (
            suffix
            and suffix != fmt
            and not (fmt == "vobsub" and suffix in {"sub", "idx"})
            and suffix in (RASTER | TEXT_DATA | MEDIA | RAW | {"pdf", "docx", "xlsx", "txt", "zip"})
        ):
            notes.append(f"Content looks like {fmt.upper()} despite the {file.suffix} extension.")
        if kind == "image" and fmt == "png" and len(head) > 25 and head[24] == 16:
            details["precision"] = 16
        if kind == "image" and details and details.get("precision") == 16:
            notes.append(f"16-bit {fmt.upper()}. Standard raster edits may reduce channels to 8 bits.")
        if kind == "fixed":
            notes.append(
                "Choose fixed pages for appearance, reflow for Unicode text or OCR for scans. Some XPS graphics are unsupported."
            )
        if fmt == "hwpx":
            notes.append(
                "Reflows the HWPX body and tables. Headers, footers and images are excluded. Extract embedded media separately."
            )
        if fmt in {"dif", "slk"} and kind == "table":
            notes.append(
                "Only stored cell values are read. Formatting, expressions, named ranges and macros are excluded."
            )
        if fmt == "scc":
            notes.append(
                "SCC reads one caption channel at a time. Roll-up lines are flattened. Styling is lost and an uncleared final display has an estimated end."
            )
        if fmt == "msg":
            notes.append(
                "Reads the plain or HTML body and selected headers. Legacy text uses Windows-1252."
            )
            if details and details.get("other_attachments"):
                notes.append("Linked items and embedded Outlook objects are excluded from attachments.")
        if details and details.get("macros"):
            notes.append("Macro-capable package. Macros are never run and may be discarded.")
        if details and details.get("container") in {"libopenmpt", "libmodplug"}:
            notes.append(
                "Tracker playback is synthesized from patterns and samples. Instruments, effects and timing can vary."
            )
            if details["container"] == "libmodplug":
                notes.append("The available tracker reader may play only the first song.")
        return Info(str(file), kind, fmt, stat.st_size, stat.st_mtime_ns, details or {}, notes, evidence)

    with file.open("rb") as stream:
        head = stream.read(65536)
    if head.startswith((b"MZ", b"\x7fELF", b"\xca\xfe\xba\xbe", b"\x00asm")):
        raise Problem("Executable content is not a conversion input.", "unsupported")
    if head.startswith((b"PG", b"# VobSub index file", b"\0\0\1\xba")):
        from .engines import subpictures

        if item := subpictures.inspect(file, head):
            fmt, details = item
            if fmt == "vobsub":
                notes.append("The matching IDX and SUB are processed together.")
            else:
                notes.append(
                    "These captions are pictures. Save the images or review the OCR text before use."
                )
            return found("bitmap-subtitle", fmt, details, "Presentation graphics or VobSub index")
    if head[3:11] in {b"STL25.01", b"STL30.01"}:
        from .engines import ebu

        details = ebu.inspect(head, stat.st_size)
        notes.append(
            "STL caption text and timing only. Styling, comments, placement and private records are omitted."
        )
        if details["programme_start"]:
            notes.append(
                "Times start at the programme origin by default. Select the original clock to keep absolute times."
            )
        return found("subtitle", "stl", details, "EBU STL header and timing block lengths")
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return found(*inspect_package(file), "ZIP directory and package parts")
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return found(*ole_info(file), "Compound storage streams")
    if head.startswith(b"\xffWPC") and head[8:10] == b"\x01\x0a":
        if len(head) < 16:
            raise Problem("Incomplete WordPerfect header.", "corrupt")
        if head[12:14] != b"\0\0":
            raise Problem("Encrypted WordPerfect document.", "encrypted")
        return found("document", "wpd")
    if head.startswith(b"\x01\xfe") and head[112:114] == b"\x01\0":
        return found("document", "wps")
    if head.startswith(b"HWP Document File V3.00"):
        return found("document", "hwp")
    if head.startswith(b"WordPro\0"):
        return found("document", "lwp")
    if head.startswith(b"SIMPLE  =") and b"BITPIX  =" in head[:2880] and b"NAXIS   =" in head[:2880]:
        cards = {}
        for pos in range(0, len(head) - 79, 80):
            card = head[pos : pos + 80].decode("ascii", "replace")
            if card[:8].strip() == "END":
                break
            if card[8:10] == "= ":
                cards[card[:8].strip()] = card[10:].split("/", 1)[0].strip(" '")
        planes = cards.get("NAXIS")
        if (
            planes not in {"2", "3"}
            or planes == "3"
            and (cards.get("NAXIS3"), cards.get("CTYPE3", "").upper())
            not in {("3", "RGB"), ("4", "RGB"), ("4", "RGBA")}
        ):
            raise Problem(
                "Only a primary FITS image or an explicitly labeled RGB(A) cube can be rendered.",
                "feature",
            )
        if not tools.get("ffprobe") or not tools.get("ffmpeg"):
            raise Problem("FFmpeg and FFprobe are needed to preserve FITS image planes.", "dependency")
        kind, fmt, details = media_info(file, tools, suffix, head)
        if kind != "codec-image" or fmt != "fits":
            raise Problem("FITS primary image cannot be decoded.", "feature")
        channels = cards.get("NAXIS3", "1")
        pixels = details["streams"][0].get("pix_fmt", "")
        if (channels == "4" and not pixels.startswith("gbrap")) or (
            channels == "3" and not pixels.startswith("gbrp")
        ):
            raise Problem("FITS decoder did not retain the expected color planes.", "feature")
        notes.append(
            "Renders the primary image. Extra HDUs, coordinates, measurement units and calibration are lost."
        )
        return found(kind, fmt, details, "FITS cards and decoded image planes")
    if re.match(rb"^P[Ff]\s+\d+\s+\d+\s+[+-]?[\d.]+\s", head) and tools.get("ffprobe"):
        # Pillow identifies grayscale FloatMaps as PPM and interprets their rows differently.
        return found(*media_info(file, tools, suffix, head), "Portable FloatMap header and FFprobe")
    if head.startswith(b"PAR1"):
        return found("table", "parquet")
    if head.startswith(b"ARROW1"):
        return found("table", "arrow")
    if head.startswith(b"MThd"):
        return found("midi", "mid")
    from . import native_archive

    if archive_format := native_archive.signature(head):
        if not tools.get("libarchive"):
            return found("archive", archive_format)
        return found(
            *native_archive.inspect(file, archive_format, RASTER),
            "Archive signature and member directory",
        )
    for signature, name in (
        (b"\x1f\x8b", "gz"),
        (b"BZh", "bz2"),
        (b"\xfd7zXZ\x00", "xz"),
        (b"7z\xbc\xaf\x27\x1c", "7z"),
        (b"\x28\xb5\x2f\xfd", "zst"),
    ):
        if head.startswith(signature):
            return found("archive", name)
    if head[257:262] == b"ustar":
        return found("archive", "tar")
    # Some PDFs have a short prefix. Trust explicit container signatures first
    # so a stored member's PDF header cannot take over its containing archive.
    if b"%PDF-" in head[:1024]:
        return found("pdf", "pdf", pdf_info(file), "PDFium page tree")
    if head[60:68] in (b"BOOKMOBI", b"TEXtREAd") or head.startswith(b"!!8-Bit!!"):
        from .engines.books import identify

        fmt, details = identify(file)
        notes.append(
            "Only the legacy text edition is read. Images, bookmarks, fonts and newer Kindle layers are excluded."
        )
        return found("ebook", fmt, details, "Legacy book header and record directory")
    dng, plain_tiff = tiff_identity(file, head)
    if dng and not tools.get("rawpy"):
        raise Problem("Install the LibRaw camera reader to develop a DNG.", "dependency")
    if (
        not plain_tiff
        and (
            suffix in RAW
            or head.startswith((b"FUJIFILMCCD-RAW", b"II*\0", b"MM\0*"))
            or head[4:12] == b"ftypcrx "
        )
        and tools.get("rawpy")
    ):
        import rawpy

        try:
            with rawpy.RawPy() as raw:
                raw.open_file(str(file))
                s = raw.sizes
                check_pixels(s.raw_width, s.raw_height)
                check_pixels(s.width, s.height)
                w, h = (s.height, s.width) if s.flip in (4, 5, 6, 7) else (s.width, s.height)
                details = dict(
                    width=w,
                    height=h,
                    sensor_width=s.raw_width,
                    sensor_height=s.raw_height,
                    white_level=raw.white_level,
                    orientation=s.flip,
                )
                if dng:
                    details["dng_version"] = dng
                fmt = "dng" if dng else suffix if suffix in RAW else "raw"
                return found("camera", fmt, details, "LibRaw sensor header")
        except rawpy.LibRawError as exc:
            if dng:
                raise Problem(
                    "This DNG is damaged or uses an unsupported sensor layout.", "feature", str(exc)
                ) from exc
    if suffix in RASTER or re.match(rb"P[1-7]\s|#define \S+_width|/\* XPM \*/", head):
        raster = raster_info(file, suffix)
        if raster:
            return found(*raster, "Image decoder header")
    sample = decode_sample(head, suffix)
    if sample:
        text, encoding, guessed = sample
        kind, fmt = text_format(text, suffix)
        if guessed:
            notes.append(
                f"Character set estimated as {encoding}. Verify the preview or select another encoding."
            )
        return found(
            kind, fmt, dict(encoding=encoding, excerpt=text[:600]), "Text structure and encoding"
        )
    raster = raster_info(file, suffix)
    if raster:
        return found(*raster, "Image decoder header")
    if tracker_format(head) and not {"libopenmpt", "libmodplug"}.intersection(tools.get("demuxers", [])):
        raise Problem(
            "A tracker-capable FFmpeg and FFprobe installation is needed to play this module.",
            "dependency",
        )
    if tools.get("ffprobe"):
        try:
            return found(*media_info(file, tools, suffix, head), "FFprobe container and streams")
        except Problem as exc:
            if exc.code in {"protected", "limit", "timeout", "codec", "feature", "missing"}:
                raise
            if suffix in MEDIA | RASTER or head.startswith(
                (b"RIFF", b"ID3", b"\x89PNG", b"\xff\xd8", b"OggS")
            ):
                raise Problem(
                    "The file is damaged, mislabeled or needs an unavailable decoder.",
                    "corrupt",
                    exc.detail,
                ) from exc
    elif suffix in MEDIA or tracker_format(head):
        raise Problem("Install FFmpeg and FFprobe to inspect this media file.", "dependency")
    raise Problem(
        "Unrecognized binary format. For raw media, specify its layout explicitly.", "unsupported"
    )


SAMPLE_FORMATS = {
    "s16le": 2,
    "s24le": 3,
    "s32le": 4,
    "f32le": 4,
    "f64le": 8,
    "u8": 1,
    "s16be": 2,
    "s24be": 3,
    "s32be": 4,
    "f32be": 4,
    "alaw": 1,
    "mulaw": 1,
}
PIXEL_FORMATS = {
    "rgb24": 3,
    "bgr24": 3,
    "rgba": 4,
    "bgra": 4,
    "yuv420p": 1.5,
    "yuv422p": 2,
    "gray": 1,
    "nv12": 1.5,
}


def raw_input(path, tools, spec):
    """Explicit raw layouts are only accepted from an interactive or CLI request."""
    file = local_file(path)
    stat = file.stat()
    if not isinstance(spec, dict) or not isinstance(spec.get("format"), str):
        raise Problem("Provide a raw media layout including the sample or pixel format.", "settings")
    fmt = spec["format"]
    required = {"rate", "channels"} if fmt in SAMPLE_FORMATS else {"width", "height", "fps"}
    if fmt not in SAMPLE_FORMATS and fmt not in PIXEL_FORMATS:
        raise Problem("Unknown raw sample or pixel format.", "settings")
    if set(spec) != required | {"format"} or any(
        type(spec[key]) is not int and not (key == "fps" and type(spec[key]) is float) for key in required
    ):
        raise Problem(
            "The raw layout needs numeric values for " + ", ".join(sorted(required)) + ".", "settings"
        )
    if fmt in SAMPLE_FORMATS:
        rate, channels = int(spec["rate"]), int(spec["channels"])
        if not 8000 <= rate <= 768000 or not 1 <= channels <= 16:
            raise Problem("Invalid sample rate or channel count.", "settings")
        multiple = SAMPLE_FORMATS[fmt] * channels
        kind = "audio"
        # Use demuxer options understood by both FFprobe and FFmpeg.
        args = ["-f", fmt, "-sample_rate", str(rate), "-ch_layout", f"{channels}c"]
    elif fmt in PIXEL_FORMATS:
        w, h, fps = int(spec["width"]), int(spec["height"]), float(spec["fps"])
        check_pixels(w, h)
        if not 0.01 <= fps <= 600 or (fmt in {"yuv420p", "yuv422p", "nv12"} and (w % 2 or h % 2)):
            raise Problem("Check frame rate and even video dimensions.", "settings")
        multiple = int(PIXEL_FORMATS[fmt] * w * h)
        kind = "video"
        args = ["-f", "rawvideo", "-pixel_format", fmt, "-video_size", f"{w}x{h}", "-framerate", str(fps)]
    if not stat.st_size or stat.st_size % multiple:
        raise Problem(f"File size must be a multiple of {multiple} bytes for this layout.", "invalid")
    details = probe(file, tools, args)
    details.update(raw_args=args, raw_spec=spec)
    if kind == "video":
        details.update(width=w, height=h)
    return Info(
        str(file),
        kind,
        fmt,
        stat.st_size,
        stat.st_mtime_ns,
        details,
        ["Headerless source. Verify the provided layout and preview."],
        "Explicit raw layout",
    )
