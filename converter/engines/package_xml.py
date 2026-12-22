"""Bounded, archive-local XML access shared by packaged document readers."""

from __future__ import annotations

import re
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from ..domain import Problem
from ..safety import member_name, part_bytes


def local(node):
    return node.tag.rsplit("}", 1)[-1]


def reference(owner, target):
    """Resolve a package URI without ever accessing a filesystem path or URL."""
    if not target or re.search(r"%(?:2f|5c|00)", target, re.I):
        raise Problem("Missing or ambiguous document reference.", "unsafe")
    try:
        decoded = unquote(target, errors="strict")
    except UnicodeError as exc:
        raise Problem("Invalid document part URI.", "corrupt") from exc
    if decoded.startswith("//") or any(c in decoded for c in ("\\", ":", "?", "#", "\0")):
        raise Problem("External and ambiguous document references are disabled.", "unsafe")
    parts = [] if decoded.startswith("/") else owner.split("/")[:-1]
    for piece in decoded.removeprefix("/").split("/"):
        if piece == ".":
            continue
        if piece == "..":
            if not parts:
                raise Problem("Document reference escapes the package.", "unsafe")
            parts.pop()
        else:
            parts.append(piece)
    return member_name("/".join(parts))


def xml(z, name, limit=32 << 20):
    try:
        data = part_bytes(z, name, limit)
    except KeyError as exc:
        raise Problem(f"Missing document part {name[:140]}.", "corrupt") from exc
    try:
        root = ElementTree.fromstring(data, forbid_dtd=True)
    except DefusedXmlException as exc:
        raise Problem("Active XML declarations are disabled.", "unsafe") from exc
    except (LookupError, ParseError, ValueError) as exc:
        raise Problem(f"Damaged XML in {name[:140]}.", "corrupt", str(exc)) from exc
    return root


def total_size(z, parts, limit=128 << 20):
    size = 0
    for name in parts:
        try:
            size += z.getinfo(name).file_size
        except KeyError as exc:
            raise Problem(f"Missing document part {name[:140]}.", "corrupt") from exc
        if size > limit:
            raise Problem(
                "Document XML exceeds the processing budget. Select fewer pages or sections.", "limit"
            )
