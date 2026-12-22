"""Read embedded files as inert data with an optional checksum inventory."""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import re
import zipfile
from pathlib import PurePosixPath

from ..domain import Problem, Route
from ..safety import MAX_EXPANDED, MAX_MEMBERS, check_size, check_zip, member_name, part_bytes

ENGINES = {"attachments"}
PART_LIMIT = 128 << 20
MSG_DATA = "__substg1.0_37010102"
MEDIA_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".wav", ".mp3", ".mp4"}
PACKAGES = {
    "docx",
    "docm",
    "dotx",
    "dotm",
    "xlsx",
    "xlsm",
    "xlsb",
    "xltx",
    "xltm",
    "pptx",
    "pptm",
    "ppsx",
    "ppsm",
    "potx",
    "potm",
    "ods",
    "odt",
    "odp",
    "odg",
    "epub",
    "hwpx",
}


def routes(info, tools):
    if info.fmt in ("pdf", "msg") and not info.details.get("attachments"):
        return
    if info.fmt not in PACKAGES | {"pdf", "eml", "mbox", "msg"}:
        return
    yield Route(
        "attachments",
        "zip",
        "Extract attachments or media",
        "Extract",
        "Mail and PDF files receive a .data suffix. Treat every item as untrusted.",
    )
    yield Route(
        "attachments",
        "json",
        "Attachment inventory · SHA-256",
        "Extract",
        "Reads file contents to compute checksums. The list includes original names.",
    )


def fields(info, route, tools):
    return ()


def msg_entries(storage):
    # Only direct binary attachments. Never follow by-reference URLs, OLE objects or embedded messages.
    folders = {}
    for parts in storage.listdir(streams=True, storages=True):
        if not parts or not re.fullmatch(r"__attach_version1\.0_#[0-9a-f]{8}", parts[0], re.I):
            continue
        name = parts[0]
        folders.setdefault(name, False)
        if len(parts) == 2 and parts[1].lower() == MSG_DATA.lower():
            folders[name] = True
    selected = [name for name in sorted(folders) if folders[name]]
    return selected, len(folders) - len(selected)


def msg_stream(storage, parts, limit=PART_LIMIT):
    size = storage.get_size(parts)
    if size < 0 or size > limit:
        raise Problem("Outlook message part exceeds the size limit.", "limit")
    with storage.openstream(parts) as stream:
        data = stream.read()
    if len(data) != size:
        raise Problem("An Outlook message stream is truncated.", "corrupt")
    return data


def msg_field(storage, prop, folder=None):
    root = [folder] if folder else []
    for suffix, encoding in (("001F", "utf-16le"), ("001E", "cp1252")):
        parts = [*root, "__substg1.0_" + prop + suffix]
        if storage.exists(parts):
            data = msg_stream(storage, parts, 16384 if folder else PART_LIMIT)
            return data.decode(encoding, "replace").rstrip("\0")
    return ""


def msg_text(info):
    import olefile
    from lxml import html

    from .documents import clean_html

    check_size(info.file)
    with olefile.OleFileIO(info.path) as storage:
        result = []
        for label, prop in (("Subject", "0037"), ("From", "0C1A"), ("To", "0E04"), ("Cc", "0E03")):
            if value := msg_field(storage, prop):
                result.append(f"{label}: {value}")
        body = msg_field(storage, "1000")
        if not body:
            markup = msg_field(storage, "1013")
            if not markup and storage.exists("__substg1.0_10130102"):
                raw = msg_stream(storage, "__substg1.0_10130102")
                try:
                    markup = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    markup = raw.decode("cp1252", "replace")
            if markup.strip("\0 \n\r\t"):
                body = html.fromstring(clean_html(markup.rstrip("\0"))).text_content()
        if not body.strip():
            raise Problem(
                "No readable plain or HTML message body. RTF-only MSG messages need an EML export.",
                "feature",
            )
        return "\n".join([*result, "", body]).strip()


def msg_files(c):
    import olefile

    check_size(c.src)
    with olefile.OleFileIO(c.src) as storage:
        folders, skipped = msg_entries(storage)
        if skipped:
            c.warn(f"Skipped {skipped} by-reference, embedded or non-binary Outlook items.")
        for folder in folders:
            name = msg_field(storage, "3707", folder) or msg_field(storage, "3704", folder)
            yield name, msg_stream(storage, [folder, MSG_DATA])


def pdf_files(c):
    import pypdfium2 as pdf
    import pypdfium2.raw as raw

    with pdf.PdfDocument(c.src) as doc:
        count = doc.count_attachments()
        if count > MAX_MEMBERS:
            raise Problem("Too many embedded PDF files.", "limit")
        for index in range(count):
            part = doc.get_attachment(index)
            if raw.FPDFAttachment_GetName(part, None, 0) > 32768:
                raise Problem("PDF attachment name is too long.", "limit")
            try:
                name = part.get_name()
            except (pdf.PdfiumError, UnicodeError):
                name = ""
            if name.startswith("þÿ"):
                # Some writers encode /F as UTF-16BE even when PDFium reports a byte string.
                try:
                    name = name.encode("latin-1").decode("utf-16")
                except UnicodeError:
                    pass
            length = ct.c_ulong()
            if not raw.FPDFAttachment_GetFile(part, None, 0, ct.byref(length)):
                raise Problem("Cannot read an embedded PDF file.", "corrupt")
            if length.value > PART_LIMIT:
                raise Problem("PDF attachment exceeds the size limit.", "limit")
            data = (ct.c_ubyte * length.value)()
            if length.value and (
                not raw.FPDFAttachment_GetFile(part, data, len(data), ct.byref(length))
                or length.value != len(data)
            ):
                raise Problem("An embedded PDF file is incomplete.", "corrupt")
            yield name, memoryview(data).cast("B")


def parts(c):
    if c.info.fmt == "msg":
        yield from msg_files(c)
    elif c.info.kind == "mail":
        from .documents import mail_items

        for message in mail_items(c.info):
            for part in message.walk():
                if not (part.get_filename() or part.get_content_disposition() == "attachment"):
                    continue
                data = part.get_payload(decode=True)
                if data is not None:
                    yield part.get_filename() or "", data
                else:
                    c.warn(
                        "A nested mail object has no direct binary attachment. Readable parts are listed separately."
                    )
    elif c.info.kind == "pdf":
        yield from pdf_files(c)
    else:
        with zipfile.ZipFile(c.src) as z:
            for entry in check_zip(z, package=True):
                if not entry.is_dir() and (
                    (c.info.fmt == "hwpx" and entry.filename.startswith("BinData/"))
                    or re.search(r"(?:^|/)(?:media|pictures|images)/", entry.filename, re.I)
                ):
                    yield entry.filename, part_bytes(z, entry.filename, PART_LIMIT)


def safe_name(name, count, allow_media):
    leaf = PurePosixPath(name.replace("\\", "/")).name
    clean = re.sub(r"[^\w.-]", "_", leaf)[:150].strip(".") or "attachment"
    if not allow_media or PurePosixPath(clean).suffix.lower() not in MEDIA_EXTENSIONS:
        clean += ".data"
    return member_name(f"{count:04d}-{clean}")


def execute(c):
    from contextlib import nullcontext

    inventory = c.target == "json"
    media = c.info.fmt in PACKAGES
    records = []
    total, count, name_chars = 0, 0, 0
    if not inventory and not media:
        c.warn(
            "Attachments have a .data suffix to avoid accidental execution. Check files before opening them."
        )
    target = nullcontext() if inventory else zipfile.ZipFile(c.output, "x", zipfile.ZIP_DEFLATED)
    with target as out:
        for count, (name, data) in enumerate(parts(c), 1):
            total += len(data)
            name_chars += len(name)
            if (
                total > MAX_EXPANDED
                or len(data) > PART_LIMIT
                or count > MAX_MEMBERS
                or len(name) > 16384
                or name_chars > (4 << 20)
            ):
                raise Problem("Attachments exceed the safe size or count limit.", "limit")
            stored = safe_name(name, count, media)
            c.report(
                min(0.95, count / max(count, c.info.details.get("attachments", 0), 10)),
                f"Reading attachment {count}",
            )
            if inventory:
                records.append(
                    dict(
                        original=name,
                        file=stored,
                        bytes=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                    )
                )
            else:
                out.writestr(stored, data)
    if not count:
        raise Problem("No exportable attachments or media were found.", "empty")
    if inventory:
        c.output.write_text(json.dumps(records, ensure_ascii=True, indent=2), "utf-8")
    c.metrics.update(attachments=count, attachment_bytes=total)
