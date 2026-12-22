"""Values-only DIF and SYLK exchange. No spreadsheet expressions are executed."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from ..domain import Field, Problem

TARGETS = {"dif": "Data Interchange Format", "slk": "Symbolic Link · SYLK"}
MAX_ROWS = 1048576
MAX_COLS = 16384
MAX_CELLS = 30_000_000
MAX_LINE = 16 << 20
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
ESCAPED_BYTE = re.compile(r"\x1b([ -/])([0-?])")
INVALID = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def fields(ext):
    yield Field(
        "encoding",
        "Output character set",
        "cp1252" if ext == "dif" else "utf-8",
        [("cp1252", "Western · Windows-1252"), ("utf-8", "Unicode · UTF-8")],
        section="Legacy",
        hint="The recipient must use the same encoding. LibreOffice on Windows reads DIF as ANSI and SYLK as UTF-8.",
    )
    if ext == "slk":
        yield Field(
            "slk_logical",
            "Logical cells",
            False,
            [(False, "1 and 0"), (True, "TRUE and FALSE")],
            section="Legacy",
            hint="Use numbers for LibreOffice. Some readers turn both logical values into zero.",
        )


def _bounded(lines):
    while line := lines.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            raise Problem("A legacy spreadsheet line exceeds 16 MiB. Use shorter cells.", "limit")
        yield line


def _next(lines):
    line = next(lines, None)
    if line is None:
        raise Problem("The legacy spreadsheet ends inside a record.", "corrupt")
    return line.removesuffix("\n")


def _number(text):
    if len(text) > 1024 or not NUMBER.fullmatch(text):
        raise Problem("A legacy cell contains an invalid number.", "corrupt")
    if not any(char in text for char in ".eE"):
        return int(text)
    value = float(text)
    if not math.isfinite(value) or (value == 0 and re.search("[1-9]", text.lower().split("e")[0])):
        raise Problem("A cell exceeds the supported numeric range.", "limit")
    return value


def _index(text, limit, *, zero=False):
    if not re.fullmatch("[0-9]{1,10}", text) or not (0 if zero else 1) <= int(text) <= limit:
        raise Problem("A spreadsheet coordinate or dimension is out of range.", "limit")
    return int(text)


def _size(height, width):
    if height > MAX_ROWS or width > MAX_COLS or height * width > MAX_CELLS:
        raise Problem(
            "This table exceeds the legacy worksheet limits. Split it into smaller tables.", "limit"
        )


def _dif_text(lines):
    first = _next(lines)
    if not first.startswith('"'):
        if not first or '"' in first or any(ch.isspace() for ch in first):
            raise Problem("Invalid DIF string. Check the quotation marks.", "corrupt")
        return first
    try:
        # A single quoted field can span physical lines. Interior quotes are doubled.
        values = next(csv.reader(itertools.chain([first + "\n"], lines), strict=True))
    except csv.Error as exc:
        raise Problem("Invalid quoted DIF cell.", "corrupt", str(exc)) from exc
    if len(values) != 1:
        raise Problem("Unexpected data after a DIF cell.", "corrupt")
    return values[0]


def _dif_rows(lines, warn):
    csv.field_size_limit(MAX_LINE)
    dimensions = {}
    first = True
    while True:
        name = _next(lines).strip().upper()
        if not name or first and name != "TABLE":
            raise Problem("Missing DIF table header.", "corrupt")
        first = False
        first_part, separator, value = _next(lines).strip().partition(",")
        if not separator or not first_part.strip().isdigit():
            raise Problem("Invalid DIF header field.", "corrupt")
        _dif_text(lines)
        if name in ("VECTORS", "TUPLES"):
            if name in dimensions:
                raise Problem("Duplicate DIF dimension.", "corrupt")
            dimensions[name] = _index(value.strip(), MAX_ROWS, zero=True)
        if name == "DATA":
            break
    row = None
    height = width = 0
    while True:
        kind, comma, raw = _next(lines).partition(",")
        kind = kind.strip()
        raw = raw.strip()
        if not comma or kind not in ("-1", "0", "1") or (kind != "0" and raw != "0"):
            raise Problem("Invalid DIF data record.", "corrupt")
        if kind == "-1":
            marker = _next(lines).strip()
            if marker not in ("BOT", "EOD"):
                raise Problem("Unknown DIF row marker.", "corrupt")
            if row is not None:
                height += 1
                if not width:
                    width = len(row)
                if len(row) != width or not row:
                    raise Problem(
                        f"DIF row {height} is incomplete or has an inconsistent width.", "corrupt"
                    )
                _size(height, width)
                yield row
            if marker == "EOD":
                break
            row = []
        elif row is None:
            raise Problem("A DIF cell appears outside a row.", "corrupt")
        elif len(row) >= MAX_COLS:
            raise Problem("A DIF row is too wide.", "limit")
        elif kind == "1":
            row.append(_dif_text(lines))
        else:
            indicator = _next(lines).strip().upper()
            if indicator in ("TRUE", "FALSE") and _number(raw) == int(indicator == "TRUE"):
                row.append(indicator == "TRUE")
            elif indicator == "V" and raw in ("TRUE", "FALSE"):
                row.append(raw == "TRUE")
            elif indicator == "V":
                row.append(_number(raw))
            elif indicator in ("NA", "ERROR"):
                row.append("#N/A" if indicator == "NA" else "#ERROR!")
                warn("DIF error values became text.")
            else:
                raise Problem("Unsupported or inconsistent DIF value indicator.", "feature")
    if any(item.strip() for item in lines):
        raise Problem("Unexpected records after the end of the DIF table.", "corrupt")
    x, y = dimensions.get("VECTORS", 0), dimensions.get("TUPLES", 0)
    if x not in (0, width) or y not in (0, height):
        if (x, y) == (height, width):
            warn("The DIF header reverses row and column counts. The data records determine their order.")
        else:
            raise Problem("The number of DIF rows or columns differs from its header.", "corrupt")


def _parts(record):
    """Split SYLK fields without treating a doubled or encoded semicolon as a separator."""
    result = []
    start = 0
    index = 0
    while index < len(record):
        if record[index] == "\x1b" and ESCAPED_BYTE.match(record, index):
            index += 3
        elif record[index] != ";":
            index += 1
        elif record.startswith(";;", index):
            index += 2
        else:
            result.append(record[start:index].replace(";;", ";"))
            start = index = index + 1
            if len(result) > 4096:
                raise Problem("Too many SYLK fields in one record.", "limit")
    result.append(record[start:].replace(";;", ";"))
    return result


def _slk_value(raw, encoding):
    if raw.startswith('"'):
        if len(raw) < 2 or not raw.endswith('"'):
            raise Problem("Unclosed text field in SYLK.", "corrupt")

        def decode(match):
            byte = (ord(match[1]) - 32) * 16 + ord(match[2]) - 48
            return bytes([byte]).decode("utf-8" if encoding == "utf-8-sig" else encoding)

        value = ESCAPED_BYTE.sub(decode, raw[1:-1])
        if INVALID.search(value):
            raise Problem(
                "Unsupported SYLK character escape. Export as Unicode in the original program.", "feature"
            )
        return value
    if raw in ("TRUE", "FALSE"):
        return raw == "TRUE"
    if raw in {"#N/A", "#VALUE!", "#NUM!", "#DIV/0!", "#NULL!", "#NAME?", "#REF!"}:
        return raw
    return _number(raw)


def _slk_rows(lines, db, encoding, warn):
    if _parts(_next(lines))[0] != "ID":
        raise Problem("Missing SYLK identifier.", "corrupt")
    # Coordinates can arrive in column order. Sort them on disk without
    # allocating a whole grid for a single sparse reference far from the origin.
    db.execute("CREATE TABLE cells(y INTEGER, x INTEGER, value TEXT, PRIMARY KEY(y,x)) WITHOUT ROWID")
    x = y = 1
    width = height = 0
    for line in lines:
        record = line.removesuffix("\n")
        if not record.strip():
            continue
        if record == "E":
            break
        kind, *parts = _parts(record)
        if kind == "O" and "E" in parts:
            raise Problem("SYLK macro sheets are disabled. Supply a values-only table.", "unsafe")
        if kind not in {"B", "C", "F"}:
            if kind == "ID":
                raise Problem("Unexpected additional SYLK header.", "corrupt")
            continue
        fields = {}
        for piece in parts:
            key = piece[:1]
            if key in ("X", "Y", "K", "E", "S", "M"):
                if key in fields and key in ("X", "Y", "K"):
                    raise Problem("Duplicate coordinate or value in a SYLK record.", "corrupt")
                fields[key] = piece[1:]
        if kind == "B":
            width = max(width, _index(fields.get("X", "0"), MAX_COLS, zero=True))
            height = max(height, _index(fields.get("Y", "0"), MAX_ROWS, zero=True))
            _size(height, width)
            continue
        if "X" in fields:
            x = _index(fields["X"], MAX_COLS)
        if "Y" in fields:
            y = _index(fields["Y"], MAX_ROWS)
        if kind == "F":
            continue
        if {"E", "S", "M"} & fields.keys():
            if "K" not in fields:
                raise Problem(
                    f"SYLK cell at row {y}, column {x} has no stored result. Export values from the original program.",
                    "feature",
                )
            warn("Read cached SYLK cell values. Formulas were ignored and results may be stale.")
        if "K" not in fields:
            continue
        height, width = max(y, height), max(x, width)
        _size(height, width)
        value = _slk_value(fields["K"], encoding)
        try:
            db.execute("INSERT INTO cells VALUES(?,?,?)", (y, x, json.dumps(value, ensure_ascii=False)))
        except sqlite3.IntegrityError as exc:
            raise Problem(f"More than one SYLK value at row {y}, column {x}.", "corrupt") from exc
    else:
        raise Problem("SYLK is missing its final E record.", "corrupt")
    if any(line.strip() for line in lines):
        raise Problem("Unexpected records after the SYLK end marker.", "corrupt")
    cells = iter(db.execute("SELECT y,x,value FROM cells ORDER BY y,x"))
    cell = next(cells, None)
    if not cell:
        raise Problem("No stored SYLK values were found.", "empty")
    for n in range(1, height + 1):
        row = [None] * width
        while cell and cell[0] == n:
            row[cell[1] - 1] = json.loads(cell[2])
            cell = next(cells, None)
        yield row


def read(path, fmt, encoding, work, warn):
    try:
        with path.open(encoding=encoding) as stream:
            lines = _bounded(stream)
            if fmt == "dif":
                yield from _dif_rows(lines, warn)
            else:
                with tempfile.TemporaryDirectory(dir=work, prefix="cells-") as tmp:
                    with closing(sqlite3.connect(Path(tmp) / "values.db")) as db:
                        yield from _slk_rows(lines, db, encoding, warn)
    except UnicodeError as exc:
        raise Problem(
            "Select the character set used to write this spreadsheet.", "encoding", str(exc)
        ) from exc


def rows(c):
    encoding = c.settings.get("input_encoding") or c.info.details["encoding"]
    yield from read(c.src, c.info.fmt, encoding, c.work, c.warn)


def _prepare(c, raw, display):
    if raw is None:
        if c.target == "dif":
            c.warn("DIF stores missing cells as empty strings.")
            return ""
        return None
    value = display(raw)
    if type(value) is not type(raw):
        c.warn("Complex values and dates are exported as text.")
    if type(value) is bool and c.target == "slk" and not c.settings["slk_logical"]:
        c.warn("SYLK logical values became 1 and 0 for compatibility.")
        return int(value)
    if isinstance(value, str):
        if INVALID.search(value):
            raise Problem(
                "This table contains control characters unsupported in legacy sheets.", "feature"
            )
        if "\r" in value:
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            c.warn("Line breaks inside legacy cells were normalized.")
        if len(value) > MAX_LINE:
            raise Problem("A legacy cell exceeds 16 MiB.", "limit")
    return value


def _dif_cell(value):
    if type(value) is bool:
        return f"0,{int(value)}\n{str(value).upper()}\n"
    if isinstance(value, str):
        return '1,0\n"' + value.replace('"', '""') + '"\n'
    return f"0,{value}\nV\n"


def _slk_cell(x, y, value):
    if value is None:
        return ""
    if isinstance(value, str):
        literal = '"' + value.replace(";", ";;").replace("\n", "\x1b :") + '"'
    elif type(value) is bool:
        literal = str(value).upper()
    else:
        literal = str(value)
    return f"C;X{x};Y{y};K{literal}\n"


def _update(digest, row):
    digest.update(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode())
    digest.update(b"\n")


def write(c, records, width, display):
    """Backpatch one fixed-width count. Only the current row is held in memory."""
    fmt = c.target
    encoding = c.settings["encoding"]
    digest = hashlib.sha256()
    if fmt == "slk" and c.settings["slk_logical"]:
        c.warn(
            "Check logical SYLK cells in the receiving application. Some readers interpret TRUE as zero."
        )
    with c.output.open("xb") as stream:

        def emit(text):
            try:
                stream.write(text.replace("\n", "\r\n").encode(encoding))
            except UnicodeEncodeError as exc:
                raise Problem(
                    "A cell cannot be encoded in Windows-1252. Choose UTF-8 with a compatible reader or use XLSX.",
                    "encoding",
                    str(exc),
                ) from exc

        emit(
            f'TABLE\n0,1\n"Data"\nVECTORS\n0,{width}\n""\nTUPLES\n0,'
            if fmt == "dif"
            else f"ID;PUniversal Converter\nB;X{width};Y"
        )
        slot = stream.tell()
        emit('0000000\n""\nDATA\n0,0\n""\n' if fmt == "dif" else "0000000\n")
        for n, row in enumerate(records, 1):
            _size(n, width)
            if fmt == "dif":
                emit("-1,0\nBOT\n")
            values = [_prepare(c, raw, display) for raw in row]
            _update(digest, values)
            for x, value in enumerate(values, 1):
                record = _dif_cell(value) if fmt == "dif" else _slk_cell(x, n, value)
                if len(record) > MAX_LINE:
                    raise Problem(f"Encoded cell at row {n}, column {x} exceeds 16 MiB.", "limit")
                emit(record)
            if n % 2048 == 0:
                c.report(0.75, f"Exporting row {n:,}")
        emit("-1,0\nEOD\n" if fmt == "dif" else "E\n")
        stream.seek(slot)
        emit(f"{n:07d}")
    c.metrics["values_sha256"] = digest.hexdigest()
    c.warn(
        f"{fmt.upper()} uses {encoding.upper()}. Choose the same encoding when opening the file elsewhere."
    )


def verify(c):
    digest = hashlib.sha256()
    count = 0
    for row in read(c.output, c.target, c.settings["encoding"], c.work, c.warn):
        count += 1
        _update(digest, row)
    if count != c.metrics["rows"] + 1 or digest.hexdigest() != c.metrics["values_sha256"]:
        raise Problem("Stored legacy spreadsheet values differ from the source table.", "verification")
    return dict(format=c.target.upper(), encoding=c.settings["encoding"])
