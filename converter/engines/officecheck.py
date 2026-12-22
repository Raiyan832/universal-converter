"""Defense in depth for native Office import of a private, validated copy."""

from __future__ import annotations

import re
import zipfile
from urllib.parse import unquote, urlsplit

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from ..domain import Problem
from ..safety import check_zip

LINKS = "Linked Office resources are disabled. Embed them before exporting."
SCRIPTS = "Native Office export is disabled for scripts, macros or active objects."
FIELD = re.compile(r"(?i)\b(?:DDE(?:AUTO)?|INCLUDEPICTURE|INCLUDETEXT|LINK|DATABASE|MACROBUTTON)\b")
EXTERNAL = re.compile(
    r"(?i)\b(?:WEBSERVICE|RTD|DDE|CALL|REGISTER|EXEC|IMAGE|IMPORTXML|FILTERXML)\s*\("
    r"|(?:https?|file|ftp)://|\\\\|\[[^\]]*\.(?:xls|xlsx|xlsm|csv)\]",
    re.I,
)
SCRIPT_ELEMENTS = {
    "script",
    "event-listener",
    "event-listeners",
    "dde-source",
    "dde-link",
    "dde-links",
    "applet",
    "floating-frame",
    "plugin",
    "object-ole",
}


def check_target(target, *, hyperlink=False, odf=False):
    if not target:
        return
    value = unquote(target.strip()).replace("\\", "/")
    try:
        url = urlsplit(value)
    except ValueError as exc:
        raise Problem("Invalid Office link.", "unsafe") from exc
    if hyperlink and url.scheme.lower() in ("http", "https", "mailto"):
        return
    if (
        url.netloc
        or url.scheme
        or value.startswith("//")
        or (odf and (value.startswith("/") or ".." in url.path.split("/")))
    ):
        raise Problem(LINKS, "unsafe")


def check_xml(stream):
    # Clear completed elements during the scan. Include links inside nested ODF objects.
    tail = ""
    for _, node in ET.iterparse(stream, events=("end",), forbid_dtd=True):
        key = node.tag.rsplit("}", 1)[-1]
        lower = key.lower()
        if lower == "relationship":
            hyperlink = node.get("Type", "").lower().endswith("/hyperlink")
            if node.get("TargetMode", "").lower() == "external" and not hyperlink:
                raise Problem(LINKS, "unsafe")
            check_target(node.get("Target", ""), hyperlink=hyperlink)
        if lower in SCRIPT_ELEMENTS:
            raise Problem(SCRIPTS, "unsafe")
        if lower in {"instrtext", "fldsimple"}:
            text = tail + (node.text or "") + " ".join(node.attrib.values())
            if FIELD.search(text):
                raise Problem(LINKS, "unsafe")
            tail = text[-150:]
        if lower == "f" and node.text and EXTERNAL.search(node.text):
            raise Problem(LINKS, "unsafe")
        for attr, value in node.attrib.items():
            name = attr.rsplit("}", 1)[-1].lower()
            if name == "href":
                check_target(value, hyperlink=lower == "a", odf=True)
            if name in {"formula", "expression"} and EXTERNAL.search(value):
                raise Problem(LINKS, "unsafe")
            if name in {"macro-name", "macro", "event-name"} and value:
                raise Problem(SCRIPTS, "unsafe")
        node.clear()


def check_copy(source, info):
    """Input is already copied. Validate the bytes the native engine will see."""
    if info.details.get("macros"):
        raise Problem(SCRIPTS, "unsafe")
    if info.fmt == "rtf":
        with source.open("rb") as stream:
            tail = b""
            while block := stream.read(256 << 10):
                data = tail + block.lower()
                if re.search(rb"\\(?:object|objdata|datastore)\b", data):
                    raise Problem(SCRIPTS, "unsafe")
                if FIELD.search(data.decode("latin-1")) and b"\\fldinst" in data:
                    raise Problem(LINKS, "unsafe")
                tail = data[-1024:]
        return
    if not zipfile.is_zipfile(source):
        return
    try:
        with zipfile.ZipFile(source) as z:
            for entry in check_zip(z, package=True):
                name = entry.filename.lower()
                if (
                    name.endswith(("vbaproject.bin", "vbadata.xml"))
                    or name.startswith(("basic/", "scripts/", "macros/", "xl/macrosheets/"))
                    or "/activex/" in name
                    or "/embeddings/" in name
                ):
                    raise Problem(SCRIPTS, "unsafe")
                if name.startswith(("xl/externallinks/", "xl/querytables/", "xl/connections.xml")):
                    raise Problem(LINKS, "unsafe")
                if name.endswith((".rels", ".xml")):
                    with z.open(entry) as xml:
                        check_xml(xml)
    except (DefusedXmlException, ET.ParseError) as exc:
        raise Problem("Unsafe or malformed XML in the Office package.", "unsafe", str(exc)) from exc
