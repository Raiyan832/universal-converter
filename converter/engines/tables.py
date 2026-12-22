"""Streaming delimited/columnar tables and strict structured-data transformations."""

from __future__ import annotations

import csv
import datetime as dt
import decimal
import html
import itertools
import json
import math
import re
import tomllib
import zipfile

from ..detect import CODECS
from ..domain import Context, Field, Problem, Route
from ..safety import check_size, check_zip
from . import documents, legacy_tables
from .captions import safe_csv

ENGINES = {"table", "data", "workbook"}
OFFICE_SHEETS = {"ots", "sxc", "sdc"}
SHEETS = {"xls", "xlsm", "xlsx", "xltx", "xlsb", "ods"} | OFFICE_SHEETS
COLUMNAR = {"parquet", "arrow"}
DATA = {"json": "JSON", "yaml": "YAML", "xml": "Typed XML", "toml": "TOML"}
TARGETS = {
    "csv": "Comma-separated",
    "tsv": "Tab-separated",
    "xlsx": "Excel workbook",
    "ods": "OpenDocument sheet",
    "jsonl": "JSON Lines",
    **DATA,
    "parquet": "Apache Parquet",
    "arrow": "Arrow IPC",
    "html": "HTML table",
    "pdf": "Table to PDF",
    **legacy_tables.TARGETS,
}
FORMULA = re.compile(
    r"(?i)(?:\b(?:WEBSERVICE|HYPERLINK|RTD|CALL|REGISTER|EXEC|DDE|IMAGE|IMPORTXML|FILTERXML)\s*\(|[\[\]|])"
)


def routes(info, tools):
    if info.kind not in ("table", "data"):
        return
    if info.fmt in OFFICE_SHEETS and (not tools.get("soffice") or not documents.can_open_office(info)):
        return
    if info.fmt in ("xlsx", "xlsm"):
        yield Route(
            "workbook",
            "xlsx",
            "Excel · preserve sheets",
            "Workbook",
            "Retains cells, formulae and styles. Drops macros and external links. Advanced objects may change.",
        )
    if info.kind == "data" and info.fmt != "jsonl":
        for ext, title in DATA.items():
            yield Route(
                "data",
                ext,
                title,
                "Structured data",
                "Preserves nested keys. XML uses a typed tree. TOML requires a mapping with no nulls.",
            )
    for ext, title in TARGETS.items():
        if ext in COLUMNAR and not tools.get("pyarrow"):
            continue
        note = "One rectangular table. Column names must be unique."
        if info.fmt in legacy_tables.TARGETS or ext in legacy_tables.TARGETS:
            note += " Legacy exchange uses stored values only. Check the character set and logical cells."
        if info.fmt in SHEETS:
            note += " Uses one sheet and stored cell values. Formatting and formulas are lost."
        if info.kind == "data":
            note += " Requires a list of objects with consistent keys."
        if ext in ("csv", "tsv"):
            note += " Formula-like text is escaped by default."
        if ext in DATA and info.kind == "data" and info.fmt != "jsonl":
            continue
        yield Route("table", ext, title, "Table", note)


def fields(info, route, tools):
    if route.engine == "workbook":
        return
    yield from documents.input_fields(info)
    if info.fmt in SHEETS:
        yield Field("sheet", "Sheet number", 1, bounds=(1, 65535), hint="1 is the first worksheet")
    if info.fmt in {"csv", "tsv"}:
        yield Field(
            "delimiter",
            "Input separator",
            "\t" if info.fmt == "tsv" else ",",
            [(",", "Comma"), ("\t", "Tab"), (";", "Semicolon"), ("|", "Vertical bar")],
        )
    if info.kind == "table" and info.fmt not in COLUMNAR:
        yield Field("header", "First row contains column names", True)
    if route.target in legacy_tables.TARGETS:
        yield from legacy_tables.fields(route.target)
    if route.target in ("csv", "tsv"):
        yield Field(
            "protect",
            "Escape formula-like cells",
            True,
            hint="Prefix potentially active text with an apostrophe",
        )
        yield Field("encoding", "Output encoding", "utf-8-sig", [(v, v.upper()) for v in CODECS])
    if route.target == "parquet":
        yield Field(
            "compression",
            "Compression",
            "zstd",
            [(x, x.upper()) for x in ["zstd", "snappy", "gzip", "none"]],
        )
    if route.target == "pdf":
        yield from documents.output_fields("pdf")


def unique_pairs(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise Problem(f"Duplicate data key: {k!r}.", "invalid")
        obj[k] = v
    return obj


def load_json(text):
    def reject(value):
        raise Problem(f"Invalid JSON number {value}.", "invalid")

    return json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject)


def load_yaml(text):
    import yaml

    class StrictLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise Problem("YAML aliases are disabled to prevent recursive expansion.", "unsafe")
            return super().compose_node(parent, index)

        def construct_mapping(self, node, deep=False):
            return unique_pairs(self.construct_pairs(node, deep=True))

    return yaml.load(text, Loader=StrictLoader)


def normalize(value, depth=0):
    if depth > 100:
        raise Problem("The data is nested too deeply.", "limit")
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise Problem("Object keys must be strings for portable export.", "feature")
        return {k: normalize(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [normalize(v, depth + 1) for v in value]
    raise Problem(f"Cannot export {type(value).__name__} without changing its value.", "feature")


def unxml(root):
    def plain(node):
        out = {"tag": node.tag}
        if node.attrib:
            out["attributes"] = node.attrib
        if node.text:
            out["text"] = node.text
        if len(node):
            out["children"] = [plain(n) for n in node]
        if node.tail:
            out["tail"] = node.tail
        return out

    def typed(node):
        if node.get("type") == "object":
            return unique_pairs((n.attrib["key"], typed(n)) for n in node)
        if node.get("type") == "array":
            return [typed(n) for n in node]
        return load_json(node.text or "null")

    return typed(root) if root.tag == "data" and root.get("schema") == "universal-1" else plain(root)


def load_data(c):
    from defusedxml import ElementTree as ET

    text = documents.read_string(c.info, c.settings)
    if c.info.fmt == "json":
        return load_json(text)
    if c.info.fmt == "xml":
        return unxml(ET.fromstring(text, forbid_dtd=True))
    if c.info.fmt == "yaml":
        return load_yaml(text)
    if c.info.fmt == "toml":
        return tomllib.loads(text)
    raise Problem("Unsupported structured data.", "unsupported")


def write_data(c, data):
    import xml.etree.ElementTree as ET

    value = normalize(data)
    if c.target == "json":
        text = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    elif c.target == "yaml":
        import yaml

        text = yaml.safe_dump(value, allow_unicode=True, sort_keys=False)
    elif c.target == "toml":
        import tomli_w

        if not isinstance(value, dict):
            raise Problem("TOML needs a top-level object. Choose JSON or YAML.", "direction")
        try:
            text = tomli_w.dumps(value)
        except TypeError as exc:
            raise Problem(
                "TOML cannot represent these values. Choose JSON or YAML.", "feature", str(exc)
            ) from exc
    else:

        def build(node, obj):
            if isinstance(obj, (dict, list)):
                node.set("type", "object" if isinstance(obj, dict) else "array")
                for key, child in obj.items() if isinstance(obj, dict) else enumerate(obj):
                    sub = ET.SubElement(node, "entry")
                    if isinstance(obj, dict):
                        sub.set("key", key)
                    build(sub, child)
            else:
                node.set("type", "scalar")
                node.text = json.dumps(obj, ensure_ascii=False)

        root = ET.Element("data", schema="universal-1")
        build(root, value)
        ET.ElementTree(root).write(c.output, encoding="utf-8", xml_declaration=True)
        return
    c.output.write_text(text, encoding="utf-8", newline="\n")


def delimited(c):
    csv.field_size_limit(16 << 20)
    with c.src.open(
        encoding=c.settings["input_encoding"] or c.info.details["encoding"], newline=""
    ) as file:
        reader = csv.reader(file, delimiter=c.settings["delimiter"], strict=True)
        for i, row in enumerate(reader):
            if row:
                yield row
            if i % 2048 == 0:
                c.report(file.buffer.tell() / c.info.size * 0.8, f"Reading row {i + 1:,}")


def sheet_rows(c):
    if c.info.fmt in OFFICE_SHEETS:
        c = documents.office_intermediate(c, "xlsx")
    if zipfile.is_zipfile(c.src):
        with zipfile.ZipFile(c.src) as z:
            check_zip(z, package=True)
    n = c.settings["sheet"] - 1
    if c.info.fmt in ("xlsx", "xlsm", "xltx"):
        from openpyxl import load_workbook

        with c.src.open("rb") as f:
            book = load_workbook(f, read_only=True, data_only=True, keep_links=False)
            try:
                if n >= len(book.worksheets):
                    raise Problem(f"Workbook has only {len(book.worksheets)} sheets.", "settings")
                sheet = book.worksheets[n]
                c.metrics["sheet"] = sheet.title
                if (sheet.max_row or 0) * (sheet.max_column or 0) > 50_000_000:
                    raise Problem("Oversized worksheet. Export a smaller range.", "limit")
                yield from sheet.iter_rows(values_only=True)
            finally:
                book.close()
    else:
        from python_calamine import CalamineWorkbook

        with CalamineWorkbook.from_path(str(c.src)) as book:
            if n >= len(book.sheet_names):
                raise Problem(f"Workbook has only {len(book.sheet_names)} sheets.", "settings")
            sheet = book.get_sheet_by_index(n)
            if sheet.height * sheet.width > 30_000_000:
                raise Problem("Oversized worksheet.", "limit")
            c.metrics["sheet"] = sheet.name
            yield from sheet.iter_rows()


def json_records(c):
    if c.info.fmt == "jsonl":
        with c.src.open(encoding=c.settings["input_encoding"] or c.info.details["encoding"]) as f:
            for line in f:
                if line.strip():
                    yield load_json(line)
    else:
        data = load_data(c)
        if isinstance(data, dict) and set(data) == {"rows"}:
            data = data["rows"]
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            raise Problem("Table output needs an object or list of objects.", "direction")
        yield from data


def arrow_batches(c):
    import pyarrow as pa

    if c.info.fmt == "parquet":
        import pyarrow.parquet as pq

        with pq.ParquetFile(c.src, page_checksum_verification=True) as pf:
            yield from pf.iter_batches(batch_size=8192, use_threads=False)
    else:
        with pa.memory_map(str(c.src), "r") as src:
            file = pa.ipc.open_file(src)
            for i in range(file.num_record_batches):
                yield file.get_batch(i)


def source_rows(c):
    if c.info.kind == "data" or c.info.fmt in COLUMNAR:
        iterator = (
            json_records(c)
            if c.info.kind == "data"
            else (r for b in arrow_batches(c) for r in b.to_pylist())
        )
        first = next(iterator, None)
        if not isinstance(first, dict) or not first:
            raise Problem("A nonempty list of records is needed for a table.", "direction")
        keys = list(first)
        yield keys
        for i, item in enumerate(itertools.chain([first], iterator)):
            if not isinstance(item, dict) or item.keys() != first.keys():
                raise Problem(
                    f"Row {i + 1} has different columns. Normalize the keys before converting.", "invalid"
                )
            yield [item[k] for k in keys]
    else:
        if c.info.fmt in legacy_tables.TARGETS:
            rows = legacy_tables.rows(c)
        else:
            rows = sheet_rows(c) if c.info.fmt in SHEETS else delimited(c)
        first = next(rows, None)
        if not first:
            raise Problem("No data rows were found.", "empty")
        if c.settings.get("header", True):
            yield [str(v) if v is not None else "" for v in first]
        else:
            yield [f"Column {i + 1}" for i in range(len(first))]
            yield first
        yield from rows


def display(value):
    if isinstance(value, (list, dict)):
        return json.dumps(normalize(value), ensure_ascii=False)
    return "" if value is None else normalize(value)


def xlsx_rows(c, records):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill

    book = Workbook(write_only=True)
    sheet = book.create_sheet("Data")
    sheet.freeze_panes = "A2"
    for i, row in enumerate(records):
        if i >= 1048576 or len(row) > 16384:
            raise Problem("The data exceeds Excel's row or column limit. Try Parquet or CSV.", "limit")
        cells = []
        for value in row:
            if isinstance(value, (dict, list)) or type(value) is int and abs(value) >= 10**15:
                value = str(display(value))
            if isinstance(value, str) and len(value) > 32767:
                raise Problem(f"A cell in row {i + 1} exceeds Excel's length limit.", "limit")
            cell = WriteOnlyCell(sheet, value)
            if isinstance(value, str):
                cell.data_type = "s"
            if not i:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="17675C")
            cells.append(cell)
        sheet.append(cells)
    book.save(c.output)


def ods_rows(c, records):
    mime = "application/vnd.oasis.opendocument.spreadsheet"
    ns = "urn:oasis:names:tc:opendocument:xmlns:"
    with zipfile.ZipFile(c.output, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", mime, compress_type=zipfile.ZIP_STORED)
        z.writestr(
            "META-INF/manifest.xml",
            f'<manifest:manifest xmlns:manifest="{ns}manifest:1.0" manifest:version="1.3">'
            f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{mime}"/>'
            '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
            "</manifest:manifest>",
        )
        with z.open("content.xml", "w", force_zip64=True) as f:
            f.write(
                (
                    f'<office:document-content xmlns:office="{ns}office:1.0" xmlns:table="{ns}table:1.0" '
                    f'xmlns:text="{ns}text:1.0" office:version="1.3"><office:body><office:spreadsheet>'
                    '<table:table table:name="Data">'
                ).encode()
            )
            for row in records:
                f.write(b"<table:table-row>")
                for v in row:
                    if v is None:
                        f.write(b"<table:table-cell/>")
                        continue
                    text = html.escape(str(display(v)))
                    if type(v) is bool:
                        attrs = f'office:value-type="boolean" office:boolean-value="{text.lower()}"'
                    elif isinstance(v, (float, int)):
                        attrs = f'office:value-type="float" office:value="{text}"'
                    else:
                        attrs = 'office:value-type="string"'
                    text = text.replace("\n", "<text:line-break/>").replace("\t", "<text:tab/>")
                    f.write(
                        f"<table:table-cell {attrs}><text:p>{text}</text:p></table:table-cell>".encode()
                    )
                f.write(b"</table:table-row>")
            f.write(b"</table:table></office:spreadsheet></office:body></office:document-content>")


def columnar(c, batches):
    import pyarrow as pa
    import pyarrow.parquet as pq

    writer = None
    count = 0
    try:
        for batch in batches:
            if writer is None:
                writer = (
                    pq.ParquetWriter(
                        str(c.output),
                        batch.schema,
                        compression=c.settings["compression"],
                        write_page_checksum=True,
                    )
                    if c.target == "parquet"
                    else pa.ipc.new_file(str(c.output), batch.schema)
                )
            writer.write_batch(batch)
            count += batch.num_rows
    finally:
        if writer:
            writer.close()
    if not count:
        raise Problem("No data records to export.", "empty")
    c.metrics["rows"] = count


def write_rows(c: Context, headers, rows):
    if not headers or len(set(headers)) != len(headers) or not all(k.strip() for k in headers):
        raise Problem(
            "Column names must be unique and nonempty. Try disabling the header option.", "invalid"
        )

    def checked():
        count = 0
        for count, row in enumerate(rows, 1):
            if len(row) != len(headers):
                raise Problem(
                    f"Record {count} has {len(row)} columns. Expected {len(headers)}. Check the separator.",
                    "invalid",
                )
            yield row
        c.metrics.update(rows=count, columns=len(headers))

    def records():
        for row in checked():
            yield dict(zip(headers, row, strict=True))

    all_rows = itertools.chain([headers], checked())
    if c.target in legacy_tables.TARGETS:
        legacy_tables.write(c, all_rows, len(headers), display)
    elif c.target in ("csv", "tsv"):
        changed = 0
        with c.output.open("w", encoding=c.settings.get("encoding", "utf-8-sig"), newline="") as f:
            writer = csv.writer(f, delimiter="," if c.target == "csv" else "\t")
            for row in all_rows:
                values = [display(v) for v in row]
                if c.settings.get("protect", True):
                    safe = [safe_csv(v) for v in values]
                    changed += sum(a != b for a, b in zip(values, safe, strict=True))
                    values = safe
                writer.writerow(values)
        if changed:
            c.warn(f"Escaped {changed} formula-like cell(s) with a leading apostrophe.")
    elif c.target in ("jsonl", "json"):
        with c.output.open("w", encoding="utf-8", newline="\n") as f:
            if c.target == "json":
                f.write("[\n")
            for i, record in enumerate(records()):
                if i and c.target == "json":
                    f.write(",\n")
                f.write(json.dumps(normalize(record), ensure_ascii=False, allow_nan=False))
                if c.target == "jsonl":
                    f.write("\n")
            if c.target == "json":
                f.write("\n]\n")
    elif c.target == "xlsx":
        xlsx_rows(c, all_rows)
    elif c.target == "ods":
        ods_rows(c, all_rows)
    elif c.target in COLUMNAR:
        import pyarrow as pa

        def batches():
            schema = None
            for chunk in itertools.batched(records(), 8192):
                batch = pa.RecordBatch.from_pylist(list(chunk))
                if schema is not None and batch.schema != schema:
                    raise Problem(
                        "Data types changed between batches. Use consistent column types or JSON Lines.",
                        "invalid",
                    )
                schema = batch.schema
                yield batch

        columnar(c, batches())
    elif c.target in ("html", "pdf"):
        lines = ['<table border="1" cellspacing="0" cellpadding="4">']
        for n, row in enumerate(all_rows):
            if (n + 1) * len(headers) > 100000:
                raise Problem("Too many cells to typeset. Use CSV or a smaller table.", "limit")
            tag = "td" if n else "th"
            lines.append(
                "<tr>" + "".join(f"<{tag}>{html.escape(str(display(v)))}</{tag}>" for v in row) + "</tr>"
            )
        lines.append("</table>")
        markup = "\n".join(lines)
        if c.target == "html":
            documents.write_html(c, markup)
        else:
            documents.render_pdf(c.output, markup, c.settings)
    else:
        check_size(c.src, 64 << 20)
        data = list(records())
        write_data(c, {"rows": data} if c.target == "toml" else data)


def workbook(c):
    import openpyxl

    check_size(c.src, 96 << 20)
    with zipfile.ZipFile(c.src) as z:
        check_zip(z, package=True)
        if any(
            n.startswith(("xl/externalLinks/", "xl/embeddings/", "xl/activeX/", "xl/macrosheets/"))
            for n in z.namelist()
        ):
            raise Problem(
                "Embedded objects or external spreadsheet links are disabled. Export sheet values instead.",
                "unsafe",
            )
    with c.src.open("rb") as source:
        book = openpyxl.load_workbook(source, keep_vba=False, keep_links=False)
        try:
            formulas = 0
            for sheet in book.worksheets:
                if sheet.max_column * sheet.max_row > 3_000_000:
                    raise Problem(
                        "Workbook too large for style-preserving export. Export one sheet instead.",
                        "limit",
                    )
                for row in sheet:
                    for cell in row:
                        if cell.data_type == "f":
                            if not isinstance(cell.value, str) or FORMULA.search(cell.value):
                                raise Problem(
                                    "Active, external or complex formulas are disabled. Export sheet values instead.",
                                    "unsafe",
                                )
                            formulas += 1
                        if cell.hyperlink and not str(cell.hyperlink.target).startswith(
                            ("https://", "http://", "mailto:")
                        ):
                            cell.hyperlink = None
            c.metrics.update(sheets=len(book.sheetnames), formulas=formulas)
            book.save(c.output)
        finally:
            book.close()


def execute(c):
    if c.route.engine == "workbook":
        return workbook(c)
    if c.route.engine == "data":
        return write_data(c, load_data(c))
    if c.target in COLUMNAR and c.info.fmt in COLUMNAR:
        return columnar(c, arrow_batches(c))
    rows = source_rows(c)
    try:
        headers = next(rows)
        write_rows(c, headers, rows)
    finally:
        rows.close()
