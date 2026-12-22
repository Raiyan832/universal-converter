"""Legacy reflowable text books. Read only plain, unprotected Palm records."""

from __future__ import annotations

import re
import struct
from collections import Counter
from itertools import pairwise

from ..domain import Field, Problem, Route
from ..safety import MAX_TEXT

ENGINES = {"book"}
INPUTS = {"mobi", "pdb", "tcr"}
TCR_MAGIC = b"!!8-Bit!!"
PALM = b"TEXtREAd"
MOBI = b"BOOKMOBI"


def require(value, reason="Incomplete or damaged ebook."):
    if not value:
        raise Problem(reason, "corrupt")


def read(file, length):
    chunk = file.read(length)
    require(len(chunk) == length)
    return chunk


def palm_header(file, length):
    raw = read(file, 78)
    kind = raw[60:68]
    require(kind in (MOBI, PALM))
    count = int.from_bytes(raw[76:78])
    require(count >= 2 and 78 + count * 8 <= length)
    records = [x[0] for x in struct.iter_unpack(">I4x", read(file, count * 8))]
    records.append(length)
    require(records[0] >= file.tell() and all(a <= b for a, b in pairwise(records)))
    require(16 <= records[1] - records[0] <= 4 << 20)
    file.seek(records[0])
    first = read(file, records[1] - records[0])
    compression, size, ntext, block = struct.unpack_from(">H2xIHH", first)
    flags = 0
    encoding = "cp1252"
    fmt = "pdb"
    if kind == MOBI:
        if first[12:14] != b"\0\0":
            raise Problem("This ebook is encrypted. Use an accessible, unprotected edition.", "protected")
        require(len(first) >= 40 and first[16:20] == b"MOBI", "Missing MOBI book header.")
        header_size, book_type, codepage, version = struct.unpack_from(">III4xI", first, 20)
        require(24 <= header_size <= len(first) - 16)
        if header_size >= 164:
            drm_offset, drm_count = struct.unpack_from(">II", first, 168)
            if drm_count or drm_offset not in (0, 0xFFFFFFFF):
                raise Problem("The ebook declares protected resources.", "protected")
        if book_type not in (2, 3, 232, 517, 518) or version >= 8:
            raise Problem(
                "This Kindle variant needs a different reader. Try exporting to an unprotected EPUB.",
                "feature",
            )
        if codepage not in (1252, 65001):
            raise Problem("Unsupported MOBI character set.", "encoding")
        if header_size >= 228:
            flags = int.from_bytes(first[240:244])
            if flags > 65535:
                raise Problem("Unsupported MOBI record trailer flags.", "feature")
        encoding = "utf-8" if codepage == 65001 else "cp1252"
        fmt = "mobi"
    if compression not in (1, 2):
        raise Problem(
            "Requires an unsupported ebook compression method. Try exporting to EPUB.", "feature"
        )
    if size > MAX_TEXT:
        raise Problem("The ebook exceeds the text size budget.", "limit")
    require(0 < ntext < count and 0 < size <= ntext * block)
    require(all(0 < records[i + 1] - records[i] <= 256 * 1024 for i in range(1, ntext + 1)))
    return (
        fmt,
        {
            "text_bytes": size,
            "records": ntext,
            "block": block,
            "compression": compression,
            "encoding": encoding,
            "flags": flags,
        },
        records[1 : ntext + 2],
    )


def palm_unpack(data, limit):
    """PalmDOC literals, small LZ references and compressed space-letter pairs."""
    pos = 0
    out = bytearray()
    while pos < len(data):
        token = data[pos]
        pos += 1
        if 1 <= token <= 8:
            require(pos + token <= len(data))
            out.extend(data[pos : pos + token])
            pos += token
        elif token < 128:
            out.append(token)
        elif token >= 192:
            out.extend((32, token ^ 128))
        else:
            require(pos < len(data))
            pair = ((token & 63) << 8) | data[pos]
            pos += 1
            distance = pair >> 3
            require(0 < distance <= len(out), "Invalid PalmDOC text reference.")
            for _ in range((pair & 7) + 3):
                out.append(out[-distance])
        require(len(out) <= limit, "PalmDOC record exceeds its declared length.")
    return out


def body_bytes(record, flags):
    # Strip only index metadata and duplicated multibyte overlap from plaintext records.
    end = len(record)
    for _ in range((flags >> 1).bit_count()):
        value = 0
        for i in range(4):
            require(end > i)
            part = record[end - i - 1]
            value |= (part & 127) << (i * 7)
            if part & 128:
                break
        else:
            raise Problem("Invalid MOBI trailer length.", "corrupt")
        require(i + 1 <= value < end)
        end -= value
    if flags & 1:
        require(end > 0)
        end -= 1 + (record[end - 1] & 3)
    require(end > 0)
    return record[:end]


def read_palm(path):
    with path.open("rb") as f:
        _, meta, offsets = palm_header(f, path.stat().st_size)
        data = bytearray()
        for a, b in pairwise(offsets):
            f.seek(a)
            chunk = body_bytes(read(f, b - a), meta["flags"])
            if meta["compression"] == 2:
                chunk = palm_unpack(chunk, meta["block"])
            require(len(chunk) <= meta["block"])
            data.extend(chunk)
            require(len(data) <= meta["text_bytes"])
        require(len(data) == meta["text_bytes"], "The book has missing or excess text records.")
    return data


def tcr_dict(file):
    require(read(file, len(TCR_MAGIC)) == TCR_MAGIC)
    return [read(file, read(file, 1)[0]) for _ in range(256)]


def read_tcr(path):
    data = bytearray()
    with path.open("rb") as f:
        table = tcr_dict(f)
        while block := f.read(8192):
            for code in block:
                require(table[code], "Undefined TCR text code.")
                data.extend(table[code])
                if len(data) > MAX_TEXT:
                    raise Problem("Expanded TCR text is too large.", "limit")
    require(data)
    return data


def identify(path):
    length = path.stat().st_size
    with path.open("rb") as stream:
        if stream.read(9) == TCR_MAGIC:
            stream.seek(0)
            tcr_dict(stream)
            require(stream.tell() < length)
            return "tcr", {"encoding": "auto"}
        stream.seek(0)
        fmt, meta, _ = palm_header(stream, length)
        if fmt == "pdb":
            meta["encoding"] = "auto"
        return fmt, meta


def text(info, choices):
    body = read_tcr(info.file) if info.fmt == "tcr" else read_palm(info.file)
    encoding = choices.get("input_encoding") or info.details["encoding"]
    if encoding == "auto":
        try:
            return body.decode("utf-8-sig")
        except UnicodeError:
            encoding = "cp1252"
    try:
        return body.decode(encoding, "strict")
    except UnicodeError as exc:
        raise Problem("Check the ebook character set and choose an input encoding.", "encoding") from exc


def plain(c):
    raw = text(c.info, c.settings)
    if c.info.fmt == "mobi":
        from lxml import html

        from .documents import clean_html

        root = html.fragment_fromstring(clean_html(raw), create_parent="div")
        for part in root.iterdescendants():
            if part.tag in ("p", "br", "div", "h1", "h2", "h3", "li", "tr"):
                part.tail = "\n" + (part.tail or "")
        raw = root.text_content()
    return raw.replace("\r\n", "\n").replace("\r", "\n").strip("\0")


def routes(info, tools):
    from .documents import readable

    if readable(info, tools):
        for ext, label in [("pdb", "PalmDOC text"), ("tcr", "Psion compressed text")]:
            yield Route(
                "book",
                ext,
                label,
                "Ebook",
                "Stores extracted text only. Check the encoding in the target reader. "
                "Layout, pictures and links are lost.",
            )


def fields(info, route, tools):
    from .documents import input_fields

    yield from input_fields(info)
    yield Field(
        "book_encoding",
        "Book character set",
        "cp1252",
        [
            ("cp1252", "Western · Windows 1252"),
            ("utf-8", "Unicode · UTF-8"),
            ("cp1251", "Cyrillic · Windows 1251"),
            ("shift_jis", "Japanese · Shift JIS"),
        ],
        section="Book",
        hint="These legacy containers have no reliable charset tag. Match the reader.",
    )
    if route.target == "pdb":
        yield Field(
            "title",
            "Palm database name",
            "",
            section="Book",
            hint="Up to 31 Western characters. Longer names are shortened.",
        )


def write_palm(path, data, title):
    # Stored PalmDOC records are standards-compatible. Include the 2-byte record list gap.
    count = (len(data) + 4095) // 4096
    header = bytearray(78)
    label = title.encode("cp1252", "replace")[:31]
    header[: len(label)] = label
    header[60:68] = PALM
    struct.pack_into(">I4xH", header, 68, count + 2, count + 1)
    offset = 78 + (count + 1) * 8 + 2
    with path.open("wb") as f:
        f.write(header)
        f.write(struct.pack(">II", offset, 1))
        for i in range(count):
            f.write(struct.pack(">II", offset + 16 + i * 4096, i + 2))
        f.write(b"\0\0")
        f.write(struct.pack(">H2xIHHI", 1, len(data), count, 4096, 0))
        f.write(data)


def write_tcr(path, data):
    # Reserve codes absent from the source for common literal word sequences.
    used = set(data)
    free = [n for n in range(255, -1, -1) if n not in used]
    table = [bytes([i]) if i in used else b"" for i in range(256)]
    pattern = re.compile(rb"[^\s]{1,60}\s")
    counts = Counter(pattern.findall(data[: 1 << 20]))
    scores = {seq: (len(seq) - 1) * n - len(seq) for seq, n in counts.items() if n > 1}
    codes = {}
    for index, seq in zip(free, sorted(scores, key=scores.get, reverse=True), strict=False):
        if scores[seq] <= 0:
            break
        table[index] = seq
        codes[seq] = bytes([index])
    with path.open("wb") as f:
        f.write(TCR_MAGIC)
        for item in table:
            f.write(bytes([len(item)]) + item)
        for pos in range(0, len(data), 1 << 18):
            chunk = data[pos : pos + (1 << 18)]
            if codes:
                chunk = pattern.sub(lambda m: codes.get(m[0], m[0]), chunk)
            f.write(chunk)


def execute(c):
    import hashlib

    from .documents import extract_text

    try:
        data = extract_text(c).encode(c.settings["book_encoding"])
    except UnicodeEncodeError as exc:
        raise Problem(
            "This edition needs a wider character set. Choose UTF-8 or EPUB.", "encoding"
        ) from exc
    if len(data) > MAX_TEXT:
        raise Problem("The book exceeds the legacy text budget.", "limit")
    c.report(0.7, "Encoding the book")
    if c.target == "pdb":
        title = c.settings["title"] or c.src.stem
        if title.encode("cp1252", "replace")[:31].decode("cp1252") != title:
            c.warn("The Palm database name was shortened or contains replacement characters.")
        write_palm(c.output, data, title)
    else:
        write_tcr(c.output, data)
    c.metrics.update(text_bytes=len(data), encoding=c.settings["book_encoding"])
    c.metrics["book_digest"] = hashlib.sha256(data).hexdigest()


def verify(c):
    import hashlib

    fmt, _ = identify(c.output)
    content = read_palm(c.output) if fmt == "pdb" else read_tcr(c.output)
    if fmt != c.target or hashlib.sha256(content).hexdigest() != c.metrics.pop("book_digest"):
        raise Problem("The legacy book does not reproduce the supplied text.", "verification")
    return {"format": fmt, "verified_bytes": len(content)}
