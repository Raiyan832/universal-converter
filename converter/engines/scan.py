"""Bounded, deterministic preprocessing for printed pages and screen captures."""

from __future__ import annotations

import math

from PIL import Image, ImageChops, ImageFilter, ImageOps

from ..safety import check_pixels


def threshold(image):
    """Otsu threshold on a grayscale image. Iterate over levels, not pixels."""
    histogram = image.histogram()
    total = sum(histogram)
    weighted = sum(i * n for i, n in enumerate(histogram))
    best, level, left, mass = 0.0, 127, 0, 0
    for i, count in enumerate(histogram):
        left += count
        mass += i * count
        right = total - left
        if left and right:
            score = (weighted * left - total * mass) ** 2 / (left * right)
            if score > best:
                best, level = score, i
    return level


def noise_level(gray):
    """Measure the median high-frequency residual on several full-resolution tiles."""
    histogram = [0] * 256
    radius = min(128, gray.width // 2, gray.height // 2)
    if radius < 8:
        return 0
    for px, py in ((0.25, 0.25), (0.75, 0.25), (0.5, 0.5), (0.25, 0.75), (0.75, 0.75)):
        x = max(0, min(gray.width - 2 * radius, int(gray.width * px) - radius))
        y = max(0, min(gray.height - 2 * radius, int(gray.height * py) - radius))
        tile = gray.crop((x, y, x + radius * 2, y + radius * 2))
        edge = ImageChops.difference(tile, tile.filter(ImageFilter.GaussianBlur(1)))
        histogram = [a + b for a, b in zip(histogram, edge.histogram(), strict=True)]
    half = sum(histogram) // 2
    for i, n in enumerate(histogram):
        half -= n
        if half <= 0:
            return i
    return 0


def normalize_paper(gray):
    """Divide by the local brightness in strips, bounding temporary float arrays."""
    import numpy as np

    paper = gray.filter(ImageFilter.BoxBlur(min(48, max(8, min(gray.size) / 32))))
    step = max(1, 2_000_000 // gray.width)
    for top in range(0, gray.height, step):
        region = (0, top, gray.width, min(gray.height, top + step))
        background = np.asarray(paper.crop(region), dtype=np.float32)
        foreground = np.asarray(gray.crop(region), dtype=np.float32)
        normalized = foreground * (200.0 / np.maximum(1, background))
        gray.paste(Image.fromarray(np.minimum(255, normalized).astype("uint8")), region)
    return gray


def clean(image, options):
    gray = image.convert("L")
    if options.get("invert"):
        gray = ImageOps.invert(gray)
    mode = options.get("cleanup", "none")
    if mode == "auto":
        mode = "noise" if noise_level(gray) >= 5 else "none"
    if mode in ("noise", "binary", "shade"):
        gray = gray.filter(ImageFilter.GaussianBlur(1 if mode == "noise" else 0.75))
        if mode == "shade":
            gray = normalize_paper(gray)
        if mode in ("binary", "shade"):
            cut = threshold(gray)
            gray = gray.point([0 if i <= cut else 255 for i in range(256)])
    if options.get("contrast"):
        gray = ImageOps.autocontrast(gray)
    return gray, mode


def correction(scan):
    """Find the rotation that concentrates ink in horizontal lines, on a reduced page."""
    import numpy as np

    width, height = scan.size
    if max(width, height) > 1250:
        ratio = 1250 / max(width, height)
        scan = scan.resize(
            (max(1, round(width * ratio)), max(1, round(height * ratio))), Image.Resampling.BILINEAR
        )
    if min(scan.size) < 30:
        return 0
    gray = scan.filter(ImageFilter.GaussianBlur(0.8))
    ink = np.asarray(gray) <= threshold(gray)
    margin = max(1, min(gray.size) // 55)
    total = ink.size
    y, x = np.nonzero(ink[margin:-margin, margin:-margin])
    if len(x) < 80 or len(x) > 0.36 * total:
        return 0
    step = max(1, math.ceil(len(x) / 90000))
    x = x[::step].astype(np.float64)
    y = y[::step].astype(np.float64)
    x -= gray.width / 2
    y += gray.width * 0.15 + 2

    def score(angle):
        line = np.rint(y - math.tan(math.radians(angle)) * x).astype(np.int32)
        rows = np.bincount(line)
        return float(np.dot(rows, rows))

    baseline = score(0)
    rough = max(range(-22, 23), key=lambda v: score(v / 2)) / 2
    angle = max((rough + i / 20 for i in range(-10, 11)), key=score)
    if abs(angle) <= 0.15 or score(angle) < baseline * 1.035:
        return 0
    return round(angle, 2)


def prepare(image, options):
    gray, mode = clean(image, options)
    angle = correction(gray) if options.get("deskew") else 0
    if angle:
        # A larger canvas protects corners and keeps the OCR boxes on the same grid as the PDF background.
        radians = abs(math.radians(angle))
        co, si = math.cos(radians), math.sin(radians)
        check_pixels(
            math.ceil(image.width * co + image.height * si) + 2,
            math.ceil(image.width * si + image.height * co) + 2,
        )
        args = dict(angle=angle, resample=Image.Resampling.BICUBIC, expand=True)
        image = image.rotate(**args, fillcolor="black" if options.get("invert") else "white")
        gray = gray.rotate(**args, fillcolor=255)
    return image, gray, mode, angle
