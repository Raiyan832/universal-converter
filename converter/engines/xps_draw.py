"""Draw a static subset of fixed-page markup into PDF paths. Never invoke a XAML loader."""

from __future__ import annotations

import io
import math
import re
import uuid
from pathlib import PurePosixPath

from fontTools.pens.basePen import BasePen
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib import TTFont
from reportlab.lib.colors import Color
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.pathobject import PDFPathObject

from ..domain import Problem
from ..safety import check_pixels, part_bytes
from .package_xml import local, reference, xml
from .xps import number


def unsupported(what):
    return Problem(f"This XPS page uses unsupported {what}. Try the text extraction route.", "feature")


def numbers(raw, amount):
    parts = re.split(r"[\s,]+", (raw or "").strip())
    if len(parts) != amount:
        raise Problem("Invalid number of XPS coordinates.", "corrupt")
    return tuple(number(x) for x in parts)


def opacity(value):
    return number(value, 1, 0)


def color(code):
    if len(code) not in (4, 5, 7, 9) or not re.fullmatch(r"#[0-9a-fA-F]+", code):
        raise unsupported("color notation")
    rgb = code[1:]
    if len(rgb) < 6:
        rgb = "".join(c * 2 for c in rgb)
    values = bytes.fromhex(rgb if len(rgb) == 8 else "ff" + rgb)
    return tuple(channel / 255 for channel in values)


class _Pen(BasePen):
    """Convert quadratic glyph outlines and page geometry to cubic PDF paths."""

    def __init__(self, glyphs=None):
        super().__init__(glyphs)
        self.path = PDFPathObject()
        self.size = 0
        self.depth = 0

    def step(self, coords):
        self.size += 1
        if self.size > 200000 or any(not math.isfinite(v) or abs(v) > 10_000_000 for v in coords):
            raise Problem("Excessive XPS path or coordinate.", "limit")

    def _moveTo(self, p):
        self.step(p)
        self.path.moveTo(*p)

    def _lineTo(self, p):
        self.step(p)
        self.path.lineTo(*p)

    def _curveToOne(self, p1, p2, p3):
        self.step((*p1, *p2, *p3))
        self.path.curveTo(*p1, *p2, *p3)

    def _closePath(self):
        self.path.close()

    def addComponent(self, glyphName, transformation):
        self.step(transformation)
        self.depth += 1
        if self.depth > 32:
            raise Problem("Excessively nested XPS font components.", "limit")
        super().addComponent(glyphName, transformation)
        self.depth -= 1


def _expanded(node):
    counts = {
        "PolyLineSegment": ("L", 2),
        "PolyBezierSegment": ("C", 6),
        "PolyQuadraticBezierSegment": ("Q", 4),
    }
    values = []
    for figure in node:
        if local(figure) == "PathGeometry.Transform":
            continue
        if local(figure) != "PathFigure" or figure.get("IsFilled", "true").lower() != "true":
            raise unsupported("partially filled path")
        start = numbers(figure.get("StartPoint"), 2)
        values.append(f"M{start[0]},{start[1]}")
        for segment in figure:
            if segment.get("IsStroked", "true").lower() != "true":
                raise unsupported("partially stroked path")
            kind = local(segment)
            if kind in counts:
                code, group = counts[kind]
                points = segment.get("Points", "").strip()
                if not points or len(points) > 2 << 20:
                    raise Problem("Missing or excessive XPS segment coordinates.", "limit")
                items = re.split(r"[,\s]+", points)
                if len(items) % group:
                    raise Problem("Incomplete XPS path segment.", "corrupt")
                values.append(code + " ".join(str(number(item)) for item in items))
            elif kind == "ArcSegment":
                rx, ry = numbers(segment.get("Size"), 2)
                x, y = numbers(segment.get("Point"), 2)
                angle = number(segment.get("RotationAngle", 0))
                large = int(segment.get("IsLargeArc", "false").lower() == "true")
                direction = int(segment.get("SweepDirection") == "Clockwise")
                values.append(f"A{rx},{ry} {angle} {large} {direction} {x},{y}")
            else:
                raise unsupported("path segment")
        if figure.get("IsClosed", "false").lower() == "true":
            values.append("Z")
    return "".join(values)


def geometry(data, transform=None):
    if not data or len(data) > 2 << 20:
        raise Problem("Missing or excessive XPS geometry.", "limit")
    rule = 0
    data = data.lstrip()
    if match := re.match(r"F\s*([01])\s*", data):
        rule = int(match[1])
        data = data[match.end() :]
    if not re.fullmatch(r"[mM][0-9MmLlHhVvCcQqSsTtAaZzEe.,+\s-]+", data):
        raise unsupported("path syntax")
    pen = _Pen()
    try:
        parse_path(data, TransformPen(pen, transform) if transform else pen)
    except (ArithmeticError, ValueError, IndexError, TypeError, AssertionError) as exc:
        raise Problem("Invalid XPS path geometry.", "corrupt", str(exc)) from exc
    return pen.path, rule


def _mappings(raw, text):
    """Yield a physical glyph ID or character, advance and offsets. Counts use UTF-16."""
    if max(len(raw), len(text)) > 1_000_000:
        raise Problem("An XPS glyph run is too long.", "limit")
    units = text.encode("utf-16-le")
    cursor = 0
    rest = 0
    mappings = raw.split(";") if raw else []
    for entry in mappings:
        pieces = entry.strip().split(",")
        if len(pieces) > 4:
            raise Problem("Invalid XPS glyph metrics.", "corrupt")
        prefix = re.fullmatch(r"(?:\(([0-9]{1,6})(?::([0-9]{1,6}))?\))?([0-9]{0,5})", pieces[0].strip())
        if not prefix or (rest and prefix[1]):
            raise Problem("Invalid XPS cluster mapping.", "corrupt")
        glyph = int(prefix[3]) if prefix[3] else None
        ch = ""
        if rest:
            if glyph is None:
                raise Problem("Missing glyph in an XPS cluster.", "corrupt")
            rest -= 1
        else:
            count = int(prefix[1] or "1")
            total = int(prefix[2] or "1")
            if count < 1 or total < 1 or (glyph is None and total != 1):
                raise Problem("Invalid XPS cluster length.", "corrupt")
            rest = total - 1
            if units:
                end = cursor + count * 2
                if end > len(units):
                    raise Problem("The XPS text and glyph counts disagree.", "corrupt")
                if glyph is None:
                    ch = units[cursor:end].decode("utf-16-le")
                    if len(ch) != 1:
                        raise unsupported("unmapped text clusters")
                cursor = end
            elif glyph is None:
                raise Problem("An XPS glyph has neither a number nor a character.", "corrupt")
        dims = (pieces[1:] + ["", "", ""])[:3]
        advance = number(dims[0], 1e6, 0) if dims[0].strip() else None
        yield glyph, ch, advance, number(dims[1] or 0), number(dims[2] or 0)
    if rest:
        raise Problem("Incomplete XPS glyph cluster.", "corrupt")
    for ch in units[cursor:].decode("utf-16-le"):
        yield None, ch, None, 0, 0


class _Font:
    def __init__(self, data, name, index, packaged):
        if packaged:
            # ECMA-388 section 9.1.7.3. Decode only the in-memory part for display.
            try:
                key = uuid.UUID(PurePosixPath(name).stem).bytes[::-1]
            except ValueError as exc:
                raise Problem("Invalid packaged XPS font name.", "corrupt") from exc
            if len(data) < 32:
                raise Problem("Incomplete XPS font.", "corrupt")
            data = bytes(a ^ b for a, b in zip(data[:32], key * 2, strict=True)) + data[32:]
        if data[:4] not in {b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"}:
            raise unsupported("font data")
        self.font = TTFont(io.BytesIO(data), fontNumber=index, lazy=True, recalcBBoxes=False)
        self.em = self.font["head"].unitsPerEm
        if self.em < 16 or self.em > 16384:
            raise Problem("Invalid XPS font scale.", "corrupt")
        self.order = self.font.getGlyphOrder()
        self.cmap = self.font.getBestCmap() if "cmap" in self.font else {}
        self.glyphs = self.font.getGlyphSet()
        self.cache = {}

    def shape(self, gid, ch):
        if gid is None:
            name = (self.cmap or {}).get(ord(ch))
        else:
            name = self.order[gid] if gid < len(self.order) else None
        if name is None or name not in self.glyphs:
            raise Problem("A referenced XPS glyph is missing from its font.", "corrupt")
        if name not in self.cache:
            glyph = self.glyphs[name]
            pen = _Pen(self.glyphs)
            glyph.draw(pen)
            if len(self.cache) >= 4096:
                self.cache.clear()
            self.cache[name] = (pen.path if pen.size else None, number(glyph.width))
        return self.cache[name]


class Page:
    def __init__(self, z, name, canvas, warn):
        self.z = z
        self.name = name
        self.canvas = canvas
        self.warn = warn
        self.fonts = {}
        self.resources = {}
        self.resource_size = 0
        self.glyph_count = 0
        self.packaged_types = None

    def resource(self, target, limit):
        try:
            member = self.z.getinfo(target)
        except KeyError as exc:
            raise Problem("Missing internal XPS resource.", "corrupt") from exc
        self.resource_size += member.file_size
        if self.resource_size > 128 << 20:
            raise Problem("Excessive resource data on a single XPS page.", "limit")
        return part_bytes(self.z, target, limit)

    def getfont(self, uri):
        if uri in self.fonts:
            return self.fonts[uri]
        if len(self.fonts) >= 128:
            raise Problem("Too many fonts on one page.", "limit")
        if self.packaged_types is None:
            self.packaged_types = set()
            for node in xml(self.z, "[Content_Types].xml", 4 << 20):
                if node.get("ContentType", "").lower().endswith(".obfuscated-opentype"):
                    if "Extension" in node.attrib:
                        self.packaged_types.add("." + node.get("Extension").lower())
                    if "PartName" in node.attrib:
                        self.packaged_types.add(reference("", node.get("PartName")))
        part, _, index = uri.partition("#")
        if index and not re.fullmatch(r"[0-9]{1,4}", index):
            raise unsupported("font collection selector")
        part = reference(self.name, part)
        packaged = (
            part in self.packaged_types or PurePosixPath(part).suffix.lower() in self.packaged_types
        )
        font = _Font(self.resource(part, 32 << 20), part, int(index or 0), packaged)
        self.fonts[uri] = font
        return font

    def glyphs(self, node, alpha):
        if node.get("IsSideways", "false").lower() == "true":
            raise unsupported("sideways glyphs")
        if node.get("StyleSimulations", "None") != "None":
            self.warn("XPS simulated bold or italic styling may differ from the printed original.")
        x = number(node.get("OriginX", 0))
        y = number(node.get("OriginY", 0))
        em = number(node.get("FontRenderingEmSize"), 19200, 0.001)
        text = node.get("UnicodeString", "").removeprefix("{}")
        raw = node.get("Indices", "")
        if not text and not raw:
            return
        fill = self.attr(node, "Fill")
        if not self.solid("#000000" if fill is None else fill, alpha, False):
            raise unsupported("text brush")
        try:
            font = self.getfont(node.get("FontUri", ""))
            scale = em / font.em
            rtl = int(node.get("BidiLevel", 0)) % 2
            for gid, ch, advance, u, v in _mappings(raw, text):
                self.glyph_count += 1
                if self.glyph_count > 200000:
                    raise Problem("Excessive glyph count on an XPS page.", "limit")
                shape, width = font.shape(gid, ch)
                natural = width * scale
                step = natural if advance is None else advance * em / 100
                if shape is not None:
                    origin = x - natural - u * em / 100 if rtl else x + u * em / 100
                    self.canvas.saveState()
                    self.canvas.transform(scale, 0, 0, -scale, number(origin), number(y - v * em / 100))
                    self.canvas.drawPath(shape, stroke=0, fill=1, fillMode=1)
                    self.canvas.restoreState()
                x += -step if rtl else step
        except (Problem, MemoryError):
            raise
        except Exception as exc:
            raise Problem(
                "Could not render this XPS font or its glyph mappings. Try Unicode extraction.",
                "corrupt",
                str(exc),
            ) from exc

    def attr(self, node, key):
        value = node.get(key)
        if value is not None:
            match = re.fullmatch(r"\{StaticResource\s+([^{}]+)\}", value)
            if match:
                if match[1] not in self.resources:
                    raise Problem("Unknown XPS resource key.", "corrupt")
                return self.resources[match[1]]
            return value
        prop = next((child for child in node if local(child) == local(node) + "." + key), None)
        if prop is None:
            return None
        if len(prop) != 1:
            raise unsupported("property syntax")
        return prop[0]

    def solid(self, brush, alpha, stroke):
        if isinstance(brush, str):
            value = brush
        elif local(brush) == "SolidColorBrush":
            alpha *= opacity(brush.get("Opacity", 1))
            value = brush.get("Color", "")
        else:
            return False
        a, r, g, b = color(value)
        setter = self.canvas.setStrokeColorRGB if stroke else self.canvas.setFillColorRGB
        setter(r, g, b, alpha=a * alpha)
        return True

    def matrix(self, value):
        if value is not None:
            if not isinstance(value, str):
                if local(value) != "MatrixTransform":
                    raise unsupported("transform")
                value = value.get("Matrix", "")
            self.canvas.transform(*numbers(value, 6))

    def gradient(self, brush):
        if (
            brush.get("SpreadMethod", "Pad") != "Pad"
            or brush.get("MappingMode", "Absolute") != "Absolute"
        ):
            raise unsupported("gradient mapping")
        stops = []
        for node in brush.iter():
            if local(node) != "GradientStop":
                continue
            a, r, g, b = color(node.get("Color", ""))
            if a != 1:
                raise unsupported("transparent gradient stops")
            stops.append((opacity(node.get("Offset", 0)), Color(r, g, b)))
        stops.sort(key=lambda pair: pair[0])
        if len(stops) < 2 or len(stops) > 256:
            raise unsupported("gradient stop count")
        positions, colors = zip(*stops, strict=True)
        if local(brush) == "LinearGradientBrush":
            self.canvas.linearGradient(
                *numbers(brush.get("StartPoint"), 2),
                *numbers(brush.get("EndPoint"), 2),
                colors,
                positions,
            )
        else:
            center = numbers(brush.get("Center"), 2)
            if numbers(brush.get("GradientOrigin", brush.get("Center")), 2) != center:
                raise unsupported("off-center radial gradient")
            rx = number(brush.get("RadiusX"), minimum=0.001)
            ry = number(brush.get("RadiusY"), minimum=0.001)
            self.canvas.translate(*center)
            self.canvas.scale(rx, ry)
            self.canvas.radialGradient(0, 0, 1, colors, positions)

    def bitmap(self, brush):
        from PIL import Image

        if brush.get("TileMode", "None") != "None" or any(
            brush.get(k, "Absolute") != "Absolute" for k in ("ViewboxUnits", "ViewportUnits")
        ):
            raise unsupported("image tile or relative mapping")
        source = brush.get("ImageSource", "")
        if source.startswith("{"):
            raise unsupported("color-converted image")
        data = self.resource(reference(self.name, source), 64 << 20)
        vx, vy, vw, vh = numbers(brush.get("Viewbox"), 4)
        x, y, w, h = numbers(brush.get("Viewport"), 4)
        if min(w, h, vw, vh) <= 0:
            raise Problem("Invalid XPS image rectangle.", "corrupt")
        try:
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "TIFF"]) as original:
                check_pixels(*original.size)
                dx, dy = original.info.get("dpi", (96, 96))
                width = original.width * 96 / number(dx or 96, 100000, 1) * w / vw
                height = original.height * 96 / number(dy or 96, 100000, 1) * h / vh
                rendered = original.convert("RGBA")
        except (OSError, Image.DecompressionBombError, ValueError, TypeError) as exc:
            raise Problem("Damaged or unsupported embedded XPS image.", "feature", str(exc)) from exc
        clip = self.canvas.beginPath()
        clip.rect(x, y, w, h)
        self.canvas.clipPath(clip, stroke=0)
        self.canvas.translate(number(x - vx * w / vw), number(y - vy * h / vh + height))
        self.canvas.scale(1, -1)
        self.canvas.drawImage(ImageReader(rendered), 0, 0, number(width), number(height), mask="auto")

    def path_value(self, value):
        if isinstance(value, str):
            return geometry(value)
        if value is None or local(value) != "PathGeometry":
            raise unsupported("path geometry")
        transform = self.attr(value, "Transform")
        if transform is not None:
            if not isinstance(transform, str):
                if local(transform) != "MatrixTransform":
                    raise unsupported("geometry transform")
                transform = transform.get("Matrix")
            transform = numbers(transform, 6)
        data = value.get("Figures") or _expanded(value)
        path, rule = geometry(data, transform)
        return path, int(value.get("FillRule") == "NonZero") if value.get("FillRule") else rule

    def path(self, node, alpha):
        path, rule = self.path_value(self.attr(node, "Data"))
        fill = self.attr(node, "Fill")
        stroke = self.attr(node, "Stroke")
        if fill is not None:
            if self.solid(fill, alpha, False):
                self.canvas.drawPath(path, stroke=0, fill=1, fillMode=rule)
            else:
                self.canvas.saveState()
                self.canvas.clipPath(path, stroke=0, fillMode=rule)
                self.matrix(self.attr(fill, "Transform"))
                self.canvas.setFillAlpha(alpha * opacity(fill.get("Opacity", 1)))
                if local(fill) in {"LinearGradientBrush", "RadialGradientBrush"}:
                    self.gradient(fill)
                elif local(fill) == "ImageBrush":
                    self.bitmap(fill)
                else:
                    raise unsupported("brush")
                self.canvas.restoreState()
        if stroke is not None:
            if not self.solid(stroke, alpha, True):
                raise unsupported("patterned line")
            width = number(node.get("StrokeThickness", 1), 19200, 0)
            if width == 0:
                return
            self.canvas.setLineWidth(width)
            self.canvas.setLineJoin(
                {"Miter": 0, "Round": 1, "Bevel": 2}.get(node.get("StrokeLineJoin"), 0)
            )
            self.canvas.setLineCap(
                {"Flat": 0, "Round": 1, "Square": 2}.get(node.get("StrokeStartLineCap"), 0)
            )
            if node.get("StrokeDashArray"):
                pattern = [
                    number(x, 19200, 0) * width
                    for x in re.split(r"[,\s]+", node.get("StrokeDashArray").strip())
                ]
                if len(pattern) > 256 or not any(pattern):
                    raise unsupported("dash pattern")
                self.canvas.setDash(
                    pattern, number(node.get("StrokeDashOffset", 0)) * width % sum(pattern)
                )
            self.canvas.drawPath(path, stroke=1, fill=0)

    def draw_node(self, node, parent_alpha=1, depth=0):
        if depth > 64:
            raise Problem("XPS canvases are nested too deeply.", "limit")
        kind = local(node)
        alpha = parent_alpha * opacity(node.get("Opacity", 1))
        if self.attr(node, "OpacityMask") is not None:
            raise unsupported("opacity masks")
        if not alpha:
            return
        self.canvas.saveState()
        self.matrix(self.attr(node, "RenderTransform"))
        clip = self.attr(node, "Clip")
        if clip is not None:
            path, rule = self.path_value(clip)
            self.canvas.clipPath(path, stroke=0, fillMode=rule)
        if kind in ("FixedPage", "Canvas"):
            if node.get("Opacity") and alpha != parent_alpha:
                self.warn(
                    "XPS canvas transparency is applied to each object. Overlaps may look different."
                )
            scope = self.resources
            dictionary = self.attr(node, "Resources")
            if dictionary is not None:
                if (
                    isinstance(dictionary, str)
                    or local(dictionary) != "ResourceDictionary"
                    or dictionary.get("Source")
                ):
                    raise unsupported("linked resource dictionary")
                self.resources = scope.copy()
                for item in dictionary:
                    key = next((v for k, v in item.attrib.items() if k.rsplit("}", 1)[-1] == "Key"), None)
                    if key:
                        self.resources[key] = item
            for child in node:
                if local(child) in {kind + ".Resources", kind + ".RenderTransform", kind + ".Clip"}:
                    continue
                self.draw_node(child, alpha, depth + 1)
            self.resources = scope
        elif kind == "Path":
            self.path(node, alpha)
        elif kind == "Glyphs":
            self.glyphs(node, alpha)
        else:
            raise unsupported(f"page element {kind[:60]}")
        self.canvas.restoreState()

    def draw(self, root, w, h):
        self.canvas.setPageSize((w * 0.75, h * 0.75))
        self.canvas.transform(0.75, 0, 0, -0.75, 0, h * 0.75)
        try:
            self.draw_node(root)
            self.canvas.showPage()
        finally:
            for font in self.fonts.values():
                font.font.close()
