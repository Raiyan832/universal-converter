"""Fixed-page XPS / OpenXPS input, Unicode extraction and layout routes."""

from __future__ import annotations

import io
import math
import zipfile

from ..domain import Field, Problem, Route, page_indices
from ..safety import check_zip
from . import pdf
from .package_xml import local, reference, total_size, xml

ENGINES = {"xps", "xps-pages"}
NAMESPACES = {
    "http://schemas.microsoft.com/xps/2005/06": "xps",
    "http://schemas.openxps.org/oxps/v1.0": "oxps",
}


def _root(z):
    rels = xml(z, "_rels/.rels", 4 << 20)
    starts = []
    for rel in rels:
        ns = rel.get("Type", "").removesuffix("/fixedrepresentation")
        if ns not in NAMESPACES or not rel.get("Type").endswith("/fixedrepresentation"):
            continue
        if rel.get("TargetMode", "Internal") != "Internal":
            raise Problem("External XPS documents are disabled.", "unsafe")
        starts.append((ns, reference("", rel.get("Target", ""))))
    if len(starts) != 1:
        raise Problem("Expected a single XPS fixed document sequence.", "corrupt")
    return starts[0]


def _pages(z):
    ns, sequence = _root(z)
    prefix = "{" + ns + "}"
    root = xml(z, sequence, 4 << 20)
    if root.tag != prefix + "FixedDocumentSequence":
        raise Problem("Invalid XPS document sequence.", "corrupt")
    documents = [
        reference(sequence, n.get("Source", "")) for n in root if n.tag == prefix + "DocumentReference"
    ]
    if len(documents) != len(set(documents)) or len(documents) > 4096:
        raise Problem("Repeated or excessive XPS document references.", "limit")
    total_size(z, documents, 32 << 20)
    pages = []
    seen = set()
    for name in documents:
        doc = xml(z, name, 8 << 20)
        if doc.tag != prefix + "FixedDocument":
            raise Problem("Invalid XPS fixed document.", "corrupt")
        for child in doc:
            if child.tag != prefix + "PageContent":
                continue
            part = reference(name, child.get("Source", ""))
            if part in seen or part not in z.NameToInfo:
                raise Problem("Missing or repeated XPS page.", "corrupt")
            seen.add(part)
            pages.append(part)
    if not pages:
        raise Problem("There are no XPS pages to convert.", "empty")
    return ns, pages


def number(value, maximum=10_000_000, minimum=None):
    if minimum is None:
        minimum = -maximum
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise Problem("Invalid numeric XPS attribute.", "corrupt") from exc
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise Problem("XPS dimension or coordinate exceeds the supported range.", "limit")
    return result


def _page(z, ns, name):
    root = xml(z, name)
    if root.tag != "{" + ns + "}FixedPage":
        raise Problem("Incorrect XPS page root element.", "corrupt")
    w, h = (number(root.get(key), 19200, 1) for key in ("Width", "Height"))
    return root, w, h


def inspect(z):
    ns, pages = _pages(z)
    _, w, h = _page(z, ns, pages[0])
    return NAMESPACES[ns], {"pages": len(pages), "page_points": [w * 0.75, h * 0.75]}


def _selected(z, indices):
    check_zip(z, package=True)
    ns, pages = _pages(z)
    if any(i < 0 or i >= len(pages) for i in indices):
        raise Problem("An XPS page changed. Import the document again.", "changed")
    names = [pages[i] for i in indices]
    total_size(z, names)
    for name in names:
        yield name, *_page(z, ns, name)


def _runs(node, depth=0):
    if depth > 64:
        raise Problem("XPS canvases are nested too deeply.", "limit")
    for child in node:
        kind = local(child)
        if kind == "Glyphs":
            yield child
        elif kind == "Canvas":
            yield from _runs(child, depth + 1)


def text(c):
    indices = page_indices(c.settings.get("pages", ""), c.info.details["pages"])
    pages = []
    missing = 0
    with zipfile.ZipFile(c.src) as z:
        for _, root, _, _ in _selected(z, indices):
            lines = []
            baseline = previous_key = None
            pieces = []
            for run in _runs(root):
                value = run.get("UnicodeString", "").removeprefix("{}")
                if not value:
                    missing += 1
                    continue
                y = number(run.get("OriginY", 0))
                key = run.get("RenderTransform")
                if baseline is not None and (key != previous_key or abs(y - baseline) > 0.5):
                    lines.append("".join(pieces))
                    pieces = []
                pieces.append(value)
                baseline, previous_key = y, key
            if pieces:
                lines.append("".join(pieces))
            pages.append("\n".join(lines))
    result = "\n\n".join(pages)
    if not result.strip():
        raise Problem(
            "No Unicode text in the selected XPS pages. Use OCR to read the visible page.", "empty"
        )
    if missing or any(not p.strip() for p in pages):
        c.warn("Some XPS text is unavailable. Use OCR for scans or glyphs without character mappings.")
    c.warn(
        "XPS text follows the stored runs. Reading order, spacing and visibility can differ from print."
    )
    return result


def routes(info, tools):
    if info.kind != "fixed":
        return
    need = (
        ""
        if tools.get("fontTools")
        else "Install fontTools to render fixed pages. Unicode extraction may still work."
    )
    note = "Preserves page dimensions and draws glyphs as outlines. Links, document signatures and interactive features are omitted."
    yield Route("xps", "pdf", "PDF · fixed pages", "Document", note, requires=need)
    for fmt in ("png", "jpg", "webp", "tiff"):
        yield Route(
            "xps",
            fmt,
            fmt.upper() + " · one page",
            "Image",
            "Renders one fixed page at the selected resolution.",
            requires=need,
        )
    yield Route(
        "xps-pages",
        "zip",
        "Page images · fixed layout",
        "Image",
        "One picture per selected page.",
        requires=need,
    )


def fields(info, route, tools):
    if route.target == "pdf":
        yield Field("pages", "Pages", "", hint="All, or a range like 1, 3-6")
        yield Field("title", "Document title", "")
    else:
        from dataclasses import replace

        kind = "pdf-pages" if route.engine == "xps-pages" else "pdf"
        yield from pdf.fields(info, replace(route, engine=kind), tools)


def rendered(info, indices, dpi, warn):
    from reportlab.pdfgen.canvas import Canvas

    from .xps_draw import Page

    with zipfile.ZipFile(info.file) as z:
        for name, root, w, h in _selected(z, indices):
            with io.BytesIO() as out:
                canvas = Canvas(out, pageCompression=1, invariant=1)
                Page(z, name, canvas, warn).draw(root, w, h)
                canvas.save()
                yield from pdf.rendered_source(out.getvalue(), [0], dpi)


def execute(c):
    if c.target != "pdf":
        indices = (
            page_indices(c.settings["pages"], c.info.details["pages"])
            if c.target == "zip"
            else [c.settings["page"] - 1]
        )
        return pdf.export_images(c, indices, rendered(c.info, indices, c.settings["dpi"], c.warn))
    from reportlab.pdfgen.canvas import Canvas

    from .xps_draw import Page

    indices = page_indices(c.settings["pages"], c.info.details["pages"])
    canvas = Canvas(str(c.output), pageCompression=1, invariant=1)
    canvas.setCreator("Universal Converter")
    canvas.setTitle(c.settings["title"])
    with zipfile.ZipFile(c.src) as z:
        for n, (name, root, w, h) in enumerate(_selected(z, indices), 1):
            Page(z, name, canvas, c.warn).draw(root, w, h)
            c.report(0.85 * n / len(indices), f"Rendered page {indices[n - 1] + 1}")
    canvas.save()
    c.metrics["pages"] = len(indices)
    c.warn("The XPS layout PDF uses outlines for text. Use document reflow or OCR for searchable text.")
