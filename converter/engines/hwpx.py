"""Hancom OWPML reflow. Read the ordered body, never a cached preview or script."""

from __future__ import annotations

import html
import re
import zipfile

from ..domain import Problem, page_indices
from ..safety import MAX_TEXT, check_zip
from .package_xml import local, reference, total_size, xml

PACKAGE = "Contents/content.hpf"
SECTION = re.compile(r"Contents/section[0-9]+\.xml", re.I)
SPACES = {"lineBreak": "\n", "tab": "\t", "nbSpace": "\u00a0", "fwSpace": "\u3000", "hyphen": "-"}


def _order(z):
    if "META-INF/manifest.xml" in z.NameToInfo:
        metadata = xml(z, "META-INF/manifest.xml", 4 << 20)
        if any(local(item) in {"encryption-data", "encryptionData"} for item in metadata.iter()):
            raise Problem("This HWPX file is encrypted. Supply an unlocked copy.", "encrypted")
    root = xml(z, PACKAGE, 4 << 20)
    if local(root) != "package":
        raise Problem("Missing HWPX package description.", "corrupt")
    items = {}
    order = []
    for group in root:
        if local(group) == "manifest":
            for item in group:
                if local(item) != "item":
                    continue
                key = item.get("id")
                if not key or key in items:
                    raise Problem("Missing or duplicate HWPX part identifier.", "corrupt")
                items[key] = item.get("href", "")
        if local(group) == "spine":
            order.extend(node.get("idref") for node in group if local(node) == "itemref")
    sections = []
    seen = set()
    for key in order:
        if key not in items:
            raise Problem("An HWPX reading-order entry has no matching part.", "corrupt")
        target = items[key]
        name = reference("" if target.startswith("Contents/") else PACKAGE, target)
        if name == "Contents/header.xml":
            continue
        if not SECTION.fullmatch(name):
            raise Problem("Unsupported HWPX body section.", "feature")
        if name in seen or name not in z.NameToInfo:
            raise Problem("Missing or repeated HWPX body section.", "corrupt")
        seen.add(name)
        sections.append(name)
    if not sections:
        raise Problem("No HWPX body sections found in the reading order.", "empty")
    return sections


def inspect(z):
    return {"sections": len(_order(z))}


def _styles(z):
    if "Contents/header.xml" not in z.NameToInfo:
        return {}
    head = xml(z, "Contents/header.xml")
    result = {}
    for node in head.iter():
        if local(node) == "charPr" and node.get("id"):
            result[node.get("id")] = [
                tag
                for key, tag in (
                    ("bold", "strong"),
                    ("italic", "em"),
                    ("supscript", "sup"),
                    ("subscript", "sub"),
                )
                if any(local(p) == key for p in node)
            ]
    return result


def _text(node):
    parts = [node.text or ""]
    for child in node:
        parts.append(SPACES.get(local(child), ""))
        parts.append(child.tail or "")
    return "".join(parts)


def _span(cell):
    span = next((n for n in cell if local(n) == "cellSpan"), None)
    values = []
    for attr in ("rowSpan", "colSpan"):
        raw = span.get(attr, "1") if span is not None else "1"
        if not re.fullmatch(r"[1-9]\d{0,2}", raw):
            raise Problem("Invalid or excessive HWPX table span.", "limit")
        values.append(int(raw))
    return values


class _Body:
    def __init__(self, c, rich, styles):
        self.c = c
        self.rich = rich
        self.styles = styles
        self.cell_count = 0

    def table(self, node, depth):
        rows = []
        for tr in node:
            if local(tr) != "tr":
                continue
            cells = []
            for tc in tr:
                if local(tc) != "tc":
                    continue
                height, width = _span(tc)
                self.cell_count += height * width
                if self.cell_count > 100000:
                    raise Problem("Too many HWPX table cells. Select fewer sections.", "limit")
                content = [self.blocks(n, depth + 1) for n in tc if local(n) == "subList"]
                value = "\n".join(content)
                if self.rich:
                    tag = "th" if tc.get("header") in {"1", "true"} else "td"
                    cells.append(f'<{tag} rowspan="{height}" colspan="{width}">{value}</{tag}>')
                else:
                    cells.append(value.strip().replace("\n", " "))
            if cells:
                rows.append("<tr>" + "".join(cells) + "</tr>" if self.rich else "\t".join(cells))
        return '<table border="1">' + "".join(rows) + "</table>" if self.rich else "\n".join(rows)

    def inline(self, content, run):
        if not self.rich:
            return content
        value = html.escape(content).replace("\n", "<br>").replace("\t", "&#9;")
        for tag in self.styles.get(run.get("charPrIDRef"), ()):
            value = f"<{tag}>{value}</{tag}>"
        return value

    def paragraph(self, p, depth):
        parts = []

        def flush():
            text = "".join(parts)
            parts.clear()
            return '<p dir="auto">' + text + "</p>" if self.rich else text

        for run in p:
            if local(run) != "run":
                continue
            for node in run:
                kind = local(node)
                if kind == "t":
                    parts.append(self.inline(_text(node), run))
                elif kind == "tbl":
                    if parts:
                        yield flush()
                    yield self.table(node, depth)
                elif kind == "equation":
                    formula = next((n.text for n in node if local(n) == "script"), None)
                    if formula:
                        self.c.warn("HWPX equations are shown in their source notation.")
                        value = html.escape(formula)
                        parts.append(f"<code>{value}</code>" if self.rich else formula)
                elif kind == "ctrl":
                    for note in node:
                        if local(note) not in ("footNote", "endNote"):
                            continue
                        for sub in note:
                            if local(sub) == "subList":
                                if parts:
                                    yield flush()
                                content = self.blocks(sub, depth + 1)
                                yield (
                                    f"<blockquote>{content}</blockquote>" if self.rich else f"[{content}]"
                                )
        if parts:
            yield flush()

    def blocks(self, parent, depth=0):
        if depth > 16:
            raise Problem("HWPX content is nested too deeply.", "limit")
        return "\n\n".join(
            block for p in parent if local(p) == "p" for block in self.paragraph(p, depth) if block
        )


def read(c, rich=False):
    chunks = []
    length = 0
    with zipfile.ZipFile(c.src) as z:
        check_zip(z, package=True)
        order = _order(z)
        selected = [order[i] for i in page_indices(c.settings.get("sections", ""), len(order))]
        total_size(z, selected)
        reader = _Body(c, rich, _styles(z) if rich else {})
        for index, name in enumerate(selected):
            c.report(0.1 + 0.3 * index / len(selected), f"Reading section {index + 1} of {len(selected)}")
            root = xml(z, name)
            if local(root) != "sec" or not root.tag.startswith("{http://www.hancom.co.kr/hwpml/"):
                raise Problem("Invalid HWPX body section.", "corrupt")
            body = reader.blocks(root)
            if body.strip():
                length += len(body.encode("utf-8"))
                if length > MAX_TEXT:
                    raise Problem("Too much HWPX content. Select fewer sections.", "limit")
                chunks.append(body)
        c.metrics.update(sections=len(selected), table_cells=reader.cell_count)
    if not chunks:
        raise Problem("No supported HWPX text or tables were found in these sections.", "empty")
    c.warn(
        "HWPX reflow omits page layout, headers, footers, drawing objects and images. Review tables and notes."
    )
    return "\n\n".join(chunks)
