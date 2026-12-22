"""PDF rendering, page editing, assembly and table extraction. Never enable JS."""

from __future__ import annotations

import io
import math
import zipfile

from ..domain import Context, Field, Problem, Route, page_indices
from ..safety import check_pixels

ENGINES = {"pdf", "pdf-pages", "pdf-split", "pdf-merge", "pdf-tables", "pdf-layout"}
PAGE_NOTE = "Keeps page content. Removes interactive annotations, actions, attachments, bookmarks and document-level signatures."


def routes(info, tools):
    if info.kind != "pdf":
        return
    for fmt in ("png", "jpg", "webp", "tiff"):
        yield Route(
            "pdf",
            fmt,
            fmt.upper() + " · one page",
            "Image",
            "Renders a single page. Text becomes pixels.",
        )
    yield Route("pdf-pages", "zip", "Page images · ZIP", "Image", "One image per selected page.")
    yield Route(
        "pdf-layout",
        "docx",
        "Word · original page appearance",
        "Document",
        "Places each page as a full-page picture. For editable text, choose Word reflow or OCR.",
    )
    yield Route(
        "pdf-layout",
        "pptx",
        "PowerPoint · page images",
        "Document",
        "One picture per slide. Fits all pages to the first slide. Optional speaker notes use the text layer.",
    )
    yield Route("pdf", "pdf", "Select, rotate or compress pages", "PDF", PAGE_NOTE)
    yield Route("pdf-split", "zip", "Split into individual PDFs", "PDF", PAGE_NOTE)
    for fmt in ("csv", "xlsx", "json"):
        yield Route(
            "pdf-tables",
            fmt,
            fmt.upper() + " · tables",
            "Data",
            "Detects text-based tables. Use OCR first for scans. Check merged cells and reading order.",
        )


def combine(files, tools):
    if all(f.kind == "pdf" for f in files):
        yield Route(
            "pdf-merge", "pdf", "Merge PDFs", "Combine", "Appends pages in queue order. " + PAGE_NOTE
        )


def fields(info, route, tools):
    if route.engine == "pdf" and route.target != "pdf":
        yield Field("page", "Page number", 1, bounds=(1, max(1, info.details["pages"])))
    elif route.engine != "pdf-merge":
        yield Field("pages", "Pages", "", hint="All, or a range like 1, 3-6")
    if route.engine == "pdf-layout":
        yield Field(
            "format", "Picture format", "png", [("png", "PNG · lossless"), ("jpg", "JPEG · smaller")]
        )
        yield Field("quality", "JPEG quality", 92, bounds=(1, 100))
        yield Field("title", "Document title", "")
        if route.target == "pptx":
            yield Field(
                "notes",
                "Copy selectable text to speaker notes",
                False,
                hint="May include invisible text or an inaccurate reading order. Review notes before sharing.",
            )
    elif route.engine == "pdf-pages":
        yield Field(
            "format", "Image type", "png", [(x, x.upper()) for x in ("png", "jpg", "webp", "tiff")]
        )
    if route.engine == "pdf-tables":
        yield Field(
            "strategy", "Cell boundaries", "lines", [("lines", "Drawn lines"), ("text", "Text alignment")]
        )
    elif route.engine in ("pdf-merge", "pdf-split") or route.target == "pdf":
        yield Field("rotation", "Rotate pages", 0, [(x, f"{x}°") for x in (0, 90, 180, 270)])
        yield Field(
            "compress",
            "Recompress content streams",
            True,
            hint="Lossless. May not shrink an optimized file.",
        )
        yield Field("title", "Document title", "")
    else:
        yield Field("dpi", "Resolution (dpi)", 150, bounds=(36, 1200))
        if route.target in {"jpg", "webp"} or route.engine == "pdf-pages":
            yield Field("quality", "JPEG / WebP quality", 92, bounds=(1, 100))


def rendered(info, indices, dpi=150, *, dimensions=False):
    yield from rendered_source(info.file, indices, dpi, dimensions=dimensions)


def rendered_source(source, indices, dpi, *, dimensions=False):
    import pypdfium2 as pdf

    with pdf.PdfDocument(source) as doc:
        for n in indices:
            page = doc[n]
            try:
                w, h = page.get_size()
                # PDFium rounds bitmap dimensions upward. A floating-point
                # 450.00000000000006 should not resample a 450-line scan.
                scale = math.nextafter(dpi / 72, 0)
                check_pixels(math.ceil(w * scale), math.ceil(h * scale))
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().copy()
                    yield (image, (w, h)) if dimensions else image
                finally:
                    bitmap.close()
            finally:
                page.close()


def text_pages(info, indices):
    import pypdfium2 as pdf

    with pdf.PdfDocument(info.file) as doc:
        for i in indices:
            page = doc[i]
            try:
                text = page.get_textpage()
                try:
                    yield text.get_text_bounded().replace("\r\n", "\n").replace("\x00", "")
                finally:
                    text.close()
            finally:
                page.close()


def image_pdf(c: Context, images, dpi):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen.canvas import Canvas

    from .images import rgb_flat

    canvas = Canvas(str(c.output), pageCompression=1, invariant=1)
    canvas.setCreator("Universal Converter")
    count = 0
    for im in images:
        wh = (im.width * 72 / dpi, im.height * 72 / dpi)
        canvas.setPageSize(wh)
        canvas.drawImage(ImageReader(rgb_flat(im)), 0, 0, *wh)
        canvas.showPage()
        count += 1
    if not count:
        raise Problem("No images to render.", "empty")
    c.metrics["pages"] = count
    canvas.save()


def edit_pages(c: Context):
    from contextlib import ExitStack

    from pypdf import PdfReader, PdfWriter

    split = c.route.engine == "pdf-split"
    with ExitStack() as stack:
        if split:
            z = stack.enter_context(zipfile.ZipFile(c.output, "w", zipfile.ZIP_DEFLATED))
        writer = PdfWriter()
        total = sum(f.details["pages"] for f in c.files)
        count = 0
        for info in c.files:
            reader = PdfReader(stack.enter_context(info.file.open("rb")), strict=False)
            if reader.is_encrypted:
                raise Problem("Encrypted PDF cannot be edited.", "encrypted")
            for i in page_indices(c.settings.get("pages", ""), len(reader.pages)):
                if split:
                    writer = PdfWriter()
                page = writer.add_page(
                    reader.pages[i],
                    excluded_keys=(
                        "/Annots",
                        "/AA",
                        "/OpenAction",
                        "/AF",
                        "/PresSteps",
                        "/B",
                        "/Metadata",
                        "/PieceInfo",
                    ),
                )
                if c.settings["rotation"]:
                    page.rotate(c.settings["rotation"])
                if c.settings["compress"]:
                    page.compress_content_streams()
                if c.settings["title"]:
                    writer.add_metadata({"/Title": c.settings["title"]})
                if split:
                    buf = io.BytesIO()
                    writer.write(buf)
                    z.writestr(f"page-{i + 1:05d}.pdf", buf.getvalue())
                count += 1
                c.report(count / total, f"Processing page {count}")
        if not split:
            if c.settings["compress"]:
                writer.compress_identical_objects()
            writer.write(c.output)
        c.metrics["pages"] = count


def extract_tables(c):
    import pdfplumber

    from .tables import write_rows

    rows = []
    strategy = c.settings["strategy"]
    width = 0
    with pdfplumber.open(c.src) as doc:
        pages = page_indices(c.settings["pages"], len(doc.pages))
        for n, i in enumerate(pages):
            page = doc.pages[i]
            tables = page.extract_tables({"vertical_strategy": strategy, "horizontal_strategy": strategy})
            for j, table in enumerate(tables):
                for row in table:
                    rows.append([i + 1, j + 1, *row])
                    width = max(width, len(row))
                    if len(rows) > 500000:
                        raise Problem("Too many table rows. Narrow the page range.", "limit")
            page.close()
            c.report((n + 1) / len(pages) * 0.8, "Finding tables")
    if not rows:
        raise Problem("No tables found. Try different cell boundaries or OCR a scanned page.", "empty")
    headers = ["Page", "Table"] + [f"Column {i + 1}" for i in range(width)]
    write_rows(c, headers, (r + [None] * (len(headers) - len(r)) for r in rows))


def execute(c):
    if c.route.engine == "pdf-layout":
        from . import layout

        return layout.export(c, page_indices(c.settings["pages"], c.info.details["pages"]))
    if c.route.engine == "pdf-tables":
        return extract_tables(c)
    if c.route.engine in ("pdf-merge", "pdf-split") or c.target == "pdf":
        return edit_pages(c)
    indices = (
        page_indices(c.settings["pages"], c.info.details["pages"])
        if c.route.engine == "pdf-pages"
        else [c.settings["page"] - 1]
    )
    return export_images(c, indices, rendered(c.info, indices, c.settings["dpi"]))


def export_images(c, indices, bitmaps):
    if c.target == "zip":
        fmt = c.settings["format"]
        with zipfile.ZipFile(c.output, "w") as z:
            for n, im in enumerate(bitmaps):
                buf = io.BytesIO()
                im.convert("RGB").save(
                    buf, format="JPEG" if fmt == "jpg" else fmt, quality=c.settings["quality"]
                )
                z.writestr(f"page-{indices[n] + 1:05d}.{fmt}", buf.getvalue())
                c.report((n + 1) / len(indices), f"Rendered page {indices[n] + 1}")
        c.metrics["pages"] = len(indices)
    else:
        img = next(bitmaps)
        img.convert("RGB").save(c.output, quality=c.settings.get("quality", 92))
        c.metrics.update(width=img.width, height=img.height)
