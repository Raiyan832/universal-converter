"""Postconditions checked in the isolated worker before publication."""

from __future__ import annotations

import bz2
import csv
import gzip
import json
import lzma
import math
import tarfile
import tomllib
import wave
import zipfile

from .detect import detect, open_raster, probe
from .domain import Context, Problem
from .engines import captions, media, tables
from .process import run
from .safety import check_zip


def require(value, what):
    if not value:
        raise Problem(f"Output verification failed. {what}", "verification")


def verify_image(c):
    with open_raster(c.output) as im:
        from .engines.images import FORMATS

        expected = FORMATS.get(c.target)
        if expected:
            require(im.format == expected, f"Expected {expected}, found {im.format}.")
        size = im.size
        frames = getattr(im, "n_frames", 1)
        require(size[0] and size[1] and frames, "Empty image.")
        for frame in range(frames):
            im.seek(frame)
            im.load()
        if c.target not in {"ico", "icns"} and c.metrics.get("width"):
            require(size == (c.metrics["width"], c.metrics["height"]), "Unexpected image dimensions.")
        if c.metrics.get("source_frames", 0) > frames:
            c.warn("The encoder coalesced identical frames. Verify the resulting timing.")
        if c.target in ("apng", "gif", "webp") and c.route.engine == "animation" and frames == 1:
            c.warn("The source produced one distinct frame.")
        return dict(format=im.format, width=size[0], height=size[1], frames=frames)


def verify_pdf(c):
    import pypdfium2 as pdf

    with pdf.PdfDocument(c.output) as doc:
        count = len(doc)
        require(count, "PDF has no pages.")
        require(count == c.metrics.get("pages", count), "Unexpected PDF page count.")
        found = False
        for i in range(count):
            page = doc[i]
            try:
                require(
                    all(math.isfinite(v) and v > 0 for v in page.get_size()), "Invalid page dimensions."
                )
                if not found:
                    text = page.get_textpage()
                    found = bool(text.get_text_bounded().strip())
                    text.close()
                if i in (0, count - 1):
                    bitmap = page.render(scale=80 / max(page.get_size()))
                    bitmap.close()
            finally:
                page.close()
        if c.route.engine in (
            "document",
            "ocr",
            "transcribe",
            "captions",
            "screen",
            "table",
            "lecture",
            "bitmap",
        ):
            require(found, "The PDF text layer is empty.")
        return dict(format="PDF", pages=count, selectable_text=found)


def verify_media(c):
    if c.target == "pcm":
        size = c.output.stat().st_size
        require(size % 2 == 0, "Misaligned PCM samples.")
        return dict(format="PCM S16LE", bytes=size)
    if c.target == "wav":
        with c.output.open("rb") as f:
            require(f.read(4) in (b"RIFF", b"RF64"), "Expected a RIFF or RF64 header.")
        if not c.tools.get("ffprobe"):
            with wave.open(str(c.output), "rb") as f:
                require(f.getnframes() > 0, "No audio samples.")
                return dict(format="WAV", duration=f.getnframes() / f.getframerate())
    details = probe(c.output, c.tools)
    video = c.target in media.VIDEO
    # FFmpeg muxers and demuxers do not always share a name. Container labels
    # can also be lists, e.g. Matroska/WebM and the QuickTime family.
    muxer = (media.VIDEO if video else media.AUDIO)[c.target][1]
    expected = {"ipod": "mov", "adts": "aac", "mp2": "mp3", "spx": "ogg", "opus": "ogg"}.get(muxer, muxer)
    require(
        expected in details["container"].split(","),
        f"Expected {c.target.upper()} media but read {details['container'] or 'an unknown format'}.",
    )
    kind = "video" if video else "audio"
    streams = [s for s in details["streams"] if s["type"] == kind]
    require(streams and all(s["codec"] != "unknown" for s in streams), f"No readable {kind} stream.")
    for track in ("audio", "video"):
        if encoder := c.metrics.get(track + "_encoder"):
            codec = media.encoded_codec(encoder)
            require(
                any(s["type"] == track and s["codec"] == codec for s in details["streams"]),
                f"The requested {codec} {track} stream was not found.",
            )
    if video:
        actual = streams[0]
        if pixel := c.settings.get("pixel_format"):
            require(
                actual.get("pix_fmt") == pixel,
                f"Expected {pixel}, decoded {actual.get('pix_fmt', 'unknown')}. Try a compatible encoder or Automatic.",
            )
        if c.settings.get("subtitle_stream", -1) >= 0:
            require(
                any(s["type"] == "subtitle" for s in details["streams"]),
                "The selected captions are missing.",
            )
        color = c.settings.get("color", "auto")
        if color != "auto":
            expected = (
                ("bt2020", "bt2020-10", "bt2020nc") if color == "bt2020" else ("bt709", "bt709", "bt709")
            )
            tags = tuple(actual.get(k) for k in ("color_primaries", "color_transfer", "color_space"))
            require(
                tags == expected,
                "The output could not retain the selected color tags. Try H.264 or HEVC in MP4.",
            )
        elif c.route.engine == "video":
            src = media.selected_video(c)
            if src.get("color_transfer") in media.HDR:
                require(
                    src["color_transfer"] == actual.get("color_transfer"),
                    "HDR transfer information was lost. Use stream copy, a different codec or tone mapping.",
                )
            elif media.tagged_color(src) and not media.tagged_color(actual):
                c.warn("The encoded track lacks some original color tags. Display color may vary.")
        c.metrics.update(
            {
                k: actual[k]
                for k in (
                    "width",
                    "height",
                    "pix_fmt",
                    "color_primaries",
                    "color_transfer",
                    "color_space",
                    "color_range",
                )
                if k in actual
            }
        )
    if c.route.engine in {"video", "audio", "remux"} and c.settings.get("metadata", True):
        if c.info.details.get("chapters") and len(c.info.details["chapters"]) != len(details["chapters"]):
            c.warn(
                "The output chapter count differs from the source. Check whether the format or trim removed chapters."
            )
        for name in ("title", "album", "artist"):
            value = c.settings.get(name) or c.info.details.get("tags", {}).get(name)
            if value and details["tags"].get(name) != value:
                c.warn(f"The destination did not retain the {name} tag.")
    if c.route.engine == "remux":
        expected = (
            sorted((s["type"], s["codec"]) for s in c.info.details["streams"])
            if video
            else [
                (
                    "audio",
                    next(
                        s["codec"]
                        for s in c.info.streams("audio")
                        if s["index"] == c.settings["audio_stream"]
                    ),
                )
            ]
        )
        require(
            sorted((s["type"], s["codec"]) for s in details["streams"]) == expected,
            "One or more copied streams changed or disappeared.",
        )
    if c.route.engine == "narrated-video" or (
        c.route.engine == "video" and c.settings.get("audio_stream") != -1
    ):
        require(any(s["type"] == "audio" for s in details["streams"]), "Selected audio is missing.")
    if c.metrics.get("copied_audio"):
        require(
            any(
                s["type"] == "audio" and s["codec"] == c.metrics["copied_audio"]
                for s in details["streams"]
            ),
            "The original audio codec changed.",
        )
    if c.metrics.get("slide_captions"):
        require(any(s["codec"] == "mov_text" for s in details["streams"]), "Missing narration captions.")
        import pysubs2

        raw = run(
            [
                c.tool("ffmpeg"),
                "-v",
                "error",
                "-nostdin",
                *media.input_args(c, c.output),
                "-map",
                "0:s:0",
                "-c:s",
                "srt",
                "-f",
                "srt",
                "pipe:1",
            ],
            timeout=120,
            max_bytes=96 << 20,
        )
        cues = pysubs2.SSAFile.from_string(raw.decode("utf-8-sig"), format_="srt")
        require(len(cues) == c.metrics["slide_captions"], "Narration caption count changed.")
        require(
            abs(cues[-1].end / 1000 - c.metrics["narration_seconds"]) < 0.15,
            "Narration captions end early.",
        )
    if c.metrics.get("narrated_chapters"):
        require(
            c.metrics["narrated_chapters"] == len(details["chapters"]), "Audiobook chapter count changed."
        )
    expected_time = c.metrics.get("narration_seconds") or c.settings.get("seconds", 0)
    if c.route.engine in {"video", "audio"}:
        expected_time = media.segment(c)
    duration = details["duration"]
    if duration and expected_time and abs(duration - expected_time) > max(0.45, 0.035 * expected_time):
        c.warn(
            f"Measured duration {duration:.2f} s differs from expected {expected_time:.2f} s. Check timing."
        )
    sample = not c.settings.get("full_decode", False) and (not duration or duration > 120)
    args = [
        "-abort_on",
        "empty_output" if sample else "empty_output_stream",
        *media.input_args(c, c.output),
        "-map",
        "0:a?",
        "-map",
        "0:V?",
    ]
    if sample:
        args += ["-t", "3"]
    try:
        if c.settings.get("full_decode"):
            media.ff(c, [*args, "-f", "null"], "-", duration, label="Checking all media", verifying=True)
        else:
            run(
                [c.tool("ffmpeg"), "-v", "error", "-nostdin", "-xerror", *args, "-f", "null", "-"],
                timeout=240,
            )
    except Problem as exc:
        if exc.code not in {"conversion", "corrupt", "invalid"}:
            raise
        raise Problem(
            "Output verification failed. The encoded media could not be decoded cleanly.",
            "verification",
            exc.detail or str(exc),
        ) from exc
    return dict(
        format=details["container"],
        duration=round(duration, 4),
        codecs=[s["codec"] for s in details["streams"]],
        decoded="sample" if sample else "full",
    )


def verify_archive(c):
    ext = c.route.suffix
    count = 0
    if ext in ("zip", "cbz", "docx", "pptx", "xlsx", "ods", "odt", "odp", "epub"):
        with zipfile.ZipFile(c.output) as z:
            require(z.testzip() is None, "An archive entry failed its CRC check.")
            entries = z.infolist()
            count = len(entries)
            if ext == "zip" and c.route.engine == "bitmap":
                from .engines.bitmap import verify_pictures

                verify_pictures(c, z)
            if c.route.engine == "attachments":
                check_zip(z)
                require(
                    count == c.metrics["attachments"]
                    and sum(e.file_size for e in entries) == c.metrics["attachment_bytes"],
                    "Attachment inventory changed.",
                )
                if c.info.kind in ("mail", "pdf"):
                    require(
                        all(e.filename.endswith(".data") and "/" not in e.filename for e in entries),
                        "Unexpected attachment name.",
                    )
            if ext == "zip" and c.route.engine in (
                "frames",
                "pdf-pages",
                "pdf-split",
                "doc-images",
                "office-pages",
                "xps-pages",
            ):
                require(
                    count == c.metrics.get("frames", c.metrics.get("pages", count)),
                    "Missing output pages.",
                )
                if c.route.engine == "pdf-split":
                    import pypdfium2 as pdf

                    for entry in entries:
                        with pdf.PdfDocument(z.read(entry)) as doc:
                            require(len(doc) == 1, "Split page is invalid.")
                else:
                    for entry in entries[:1] + entries[-1:]:
                        with z.open(entry) as stream, open_raster(stream) as im:
                            im.load()
            if ext not in ("zip", "cbz"):
                from .detect import inspect_package

                _, kind, _ = inspect_package(c.output)
                require(kind == ext, f"Wrong package type {kind}.")
        if ext == "docx":
            from docx import Document

            doc = Document(c.output)
            require(doc.paragraphs or doc.tables or doc.inline_shapes, "Word export has no content.")
            if c.route.engine == "pdf-layout":
                count = len(doc._element.xpath(".//wp:anchor"))
                require(count == len(doc.sections) == c.metrics["pages"], "Missing Word page images.")
        if ext == "pptx":
            from pptx import Presentation

            slides = Presentation(c.output).slides
            require(len(slides), "Presentation has no slides.")
            if c.route.engine == "pdf-layout":
                require(
                    len(slides) == c.metrics["pages"] and all(len(s.shapes) == 1 for s in slides),
                    "Missing slide images.",
                )
        if ext == "xlsx":
            import openpyxl

            book = openpyxl.load_workbook(c.output, read_only=True, keep_links=False)
            require(book.sheetnames, "Missing worksheets.")
            if c.metrics.get("sheets"):
                require(len(book.sheetnames) == c.metrics["sheets"], "Unexpected sheet count.")
            book.close()
        if ext == "ods":
            from python_calamine import CalamineWorkbook

            with CalamineWorkbook.from_path(str(c.output)) as book:
                require(book.sheet_names, "Missing spreadsheets.")
        if ext in ("odt", "odp"):
            from defusedxml import ElementTree

            with zipfile.ZipFile(c.output) as z, z.open("content.xml") as xml:
                body = ElementTree.parse(xml).find(".//{*}body")
                require(body is not None and len(body) > 0, "Missing OpenDocument body.")
                if ext == "odp":
                    require(body.find(".//{*}page") is not None, "No slides in presentation.")
    elif ext == "7z":
        import py7zr

        with py7zr.SevenZipFile(c.output) as z:
            count = len(z.list())
            require(z.testzip() is None, "7z member failed checksum.")
    else:
        from contextlib import ExitStack

        with ExitStack() as stack:
            raw = stack.enter_context(c.output.open("rb"))
            if ext == "tar.zst":
                import zstandard

                raw = stack.enter_context(zstandard.ZstdDecompressor().stream_reader(raw))
            elif ext != "tar":
                opener = {"tar.gz": gzip.open, "tar.bz2": bz2.open, "tar.xz": lzma.open}[ext]
                raw = stack.enter_context(opener(raw, "rb"))
            tar = stack.enter_context(tarfile.open(mode="r|", fileobj=raw))
            for member in tar:
                require(member.isfile(), "Unexpected special TAR entry.")
                count += 1
            while raw.read(1 << 20):
                pass
    require(count and count == c.metrics.get("entries", count), "Incorrect number of archive members.")
    return dict(format=ext, entries=count)


def verify_text(c):
    ext = c.target
    if ext == "stl":
        info = detect(c.output, c.tools)
        require(info.kind == "subtitle" and info.fmt == "stl", "Invalid STL header.")
        require(
            info.details["fps"] == c.metrics["fps"] and info.details["blocks"] == c.metrics["blocks"],
            "STL frame rate or block count changed.",
        )
        require(len(captions.read_cues(info)) == c.metrics["segments"], "STL cue count changed.")
        return dict(format="EBU STL", encoding=info.details["character_table"])
    encoding = c.settings.get("encoding", "utf-8-sig")
    with c.output.open(encoding=encoding, newline="") as file:
        if ext in ("csv", "tsv"):
            csv.field_size_limit(16 << 20)
            rows = csv.reader(file, delimiter="\t" if ext == "tsv" else ",", strict=True)
            first = next(rows, None)
            require(first, "Missing table header.")
            count = 0
            for count, row in enumerate(rows, 1):
                require(len(row) == len(first), f"Different field count at row {count + 1}.")
            expected = c.metrics.get("rows", c.metrics.get("segments", count))
            require(count == expected, "CSV row count changed.")
        elif ext == "json" and "rows" in c.metrics and c.route.engine in {"table", "pdf-tables"}:
            # This writer emits one object per line. Verify the complete
            # array without materializing a large source table again.
            require(file.readline().strip() == "[", "Missing JSON table.")
            count = 0
            while line := file.readline():
                line = line.strip()
                if line == "]":
                    break
                if not line and not count:
                    continue
                count += 1
                require(
                    line.endswith(",") == (count < c.metrics["rows"]), "Invalid JSON record separator."
                )
                row = tables.load_json(line.removesuffix(","))
                require(
                    isinstance(row, dict) and len(row) == c.metrics["columns"], "JSON row shape changed."
                )
            require(
                line == "]" and count == c.metrics["rows"] and not file.read().strip(),
                "Incomplete JSON table.",
            )
        elif ext == "json":
            data = json.load(file)
            if c.route.engine == "attachments":
                require(
                    len(data) == c.metrics["attachments"]
                    and sum(i["bytes"] for i in data) == c.metrics["attachment_bytes"],
                    "Incomplete attachment list.",
                )
                require(
                    len({i["file"].casefold() for i in data}) == len(data)
                    and all(len(i["sha256"]) == 64 for i in data),
                    "Invalid attachment record.",
                )
            if c.metrics.get("segments"):
                captions.validate_package(data)
                require(len(data["segments"]) == c.metrics["segments"], "Missing transcript cues.")
        elif ext == "html" and c.route.engine == "lecture":
            from lxml import html

            doc = html.fromstring(file.read())
            require(
                len(doc.xpath("//article[@data-track]")) == c.metrics["events"],
                "Missing lecture entries.",
            )
            require(
                not doc.xpath(
                    "//script|//iframe|//object|//img[not(starts-with(@src,'data:image/jpeg;base64,'))]"
                ),
                "Unexpected active content in lecture output.",
            )
        elif ext == "jsonl":
            for line in file:
                tables.load_json(line)
        elif ext == "yaml":
            tables.load_yaml(file.read())
        elif ext == "toml":
            tomllib.loads(file.read())
        elif ext in ("xml", "fb2", "docbook", "tei", "jats", "opml", "icml"):
            from defusedxml import ElementTree

            ElementTree.parse(c.output)
        elif ext in captions.TIMED:
            info = detect(c.output, c.tools)
            info.fmt = ext
            cues = captions.read_cues(info, {"read_fps": c.settings.get("sub_fps", 25)})
            require(len(cues) > 0, "No caption cues could be read back.")
            if c.metrics.get("segments") and len(cues) != c.metrics["segments"]:
                raise Problem("Caption count changed during export. Try SRT or JSON.", "verification")
        elif ext == "rtf":
            require(file.read(10).startswith("{\\rtf"), "Invalid RTF header.")
        else:
            while file.read(1 << 18):
                pass
    return dict(format=ext.upper(), encoding=encoding)


def verify(c: Context):
    require(c.output.is_file() and c.output.stat().st_size > 0, "The engine created no data.")
    ext = c.route.suffix
    if ext == "pdf":
        result = verify_pdf(c)
    elif c.route.engine in {"encode-image", "develop"}:
        from .engines.stills import verify as verify_still

        result = verify_still(c)
    elif c.route.engine == "book":
        from .engines.books import verify as verify_book

        result = verify_book(c)
    elif ext in media.VIDEO or ext in media.AUDIO:
        result = verify_media(c)
    elif ext in (
        "zip",
        "cbz",
        "docx",
        "pptx",
        "xlsx",
        "ods",
        "odt",
        "odp",
        "epub",
        "7z",
        "tar",
    ) or ext.startswith("tar."):
        result = verify_archive(c)
    elif ext in tables.legacy_tables.TARGETS:
        result = tables.legacy_tables.verify(c)
    elif ext in tables.COLUMNAR:
        import pyarrow as pa

        if ext == "parquet":
            import pyarrow.parquet as pq

            count = pq.read_metadata(c.output).num_rows
        else:
            with pa.memory_map(str(c.output)) as raw:
                reader = pa.ipc.open_file(raw)
                count = sum(reader.get_batch(i).num_rows for i in range(reader.num_record_batches))
        require(count and count == c.metrics.get("rows", count), "Columnar record count changed.")
        result = dict(format=ext, rows=count)
    elif c.route.engine in {
        "image",
        "assemble",
        "animation",
        "still",
        "decode-image",
        "pdf",
        "comic",
        "xps",
    }:
        result = verify_image(c)
    elif ext in ("doc", "xls", "ppt"):
        require(detect(c.output, c.tools).fmt == ext, "Wrong legacy Office container.")
        result = dict(format=ext)
    else:
        result = verify_text(c)
    return {**c.metrics, **result}
