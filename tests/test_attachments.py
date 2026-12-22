"""Embedded data from generated PDF, mailbox and Windows structured storage fixtures."""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
import zipfile
from email.message import EmailMessage
from pathlib import Path

import pytest
from pypdf import PdfWriter

from converter import registry
from converter.detect import detect
from converter.domain import Problem
from converter.engines import attachments

from . import factory


def verify_pair(run_job, path, expected):
    listing = run_job(path, "attachments:json")
    data = json.loads(Path(listing.path).read_text("utf-8"))
    result = run_job(path, "attachments:zip")
    assert len(data) == len(expected)
    assert result.verification["attachment_bytes"] == sum(map(len, expected))
    assert result.verification["attachments"] == len(expected)
    with zipfile.ZipFile(result.path) as z:
        assert not z.testzip()
        assert z.namelist() == [item["file"] for item in data]
        assert len(set(z.namelist())) == len(expected)
        assert sorted(z.read(n) for n in z.namelist()) == sorted(expected)
        for item in data:
            name = item["file"]
            assert not any(ch in name for ch in "/\\:") and name.endswith(".data")
            content = z.read(name)
            assert item["bytes"] == len(content)
            assert item["sha256"] == hashlib.sha256(content).hexdigest()
    return data


def test_pdf_names_and_duplicate_attachments(tmp_path, engines, run_job):
    path = tmp_path / "資料.pdf"
    writer = PdfWriter()
    writer.add_blank_page(500, 600)
    items = [
        ("../check.exe", b"untrusted"),
        ("same.txt", b"one"),
        ("same.txt", b"two"),
        ("empty", b""),
        ("一-é.txt", bytes(range(256))),
    ]
    for name, data in items:
        writer.add_attachment(name, data)
    writer.write(path)
    info = detect(path, engines)
    assert info.details["attachments"] == 5 and "5 attachments" in info.summary
    original = factory.sha(path)
    records = verify_pair(run_job, path, [x[1] for x in items])
    names = [r["original"] for r in records]
    assert names.count("same.txt") == 2 and "一-é.txt" in names
    assert factory.sha(path) == original and not (tmp_path / "check.exe").exists()
    edited = run_job(path, "pdf:pdf")
    plain = detect(edited.path, engines)
    assert not plain.details["attachments"]
    assert not any(r.engine == "attachments" for r in registry.common_routes([info, plain], engines))


def test_plain_pdf_has_no_attachment_action(ruled_pdf, engines):
    assert not any(
        r.engine == "attachments" for r in registry.routes(detect(ruled_pdf, engines), engines)
    )


def test_pdf_attachment_limits(tmp_path, run_job, monkeypatch):
    path = tmp_path / "example.pdf"
    writer = PdfWriter()
    writer.add_blank_page(55, 55)
    writer.add_attachment("sample.dat", b"abc")
    writer.write(path)
    monkeypatch.setattr(attachments, "PART_LIMIT", 2)
    with pytest.raises(Problem) as err:
        run_job(path, "attachments:zip")
    assert err.value.code == "limit"


def test_message_empty_and_repeated_names(tmp_path, run_job):
    msg = EmailMessage()
    msg["Subject"] = "Names"
    msg["From"] = "sender@example.invalid"
    msg.set_content("Plain text")
    for data in (b"", b"abc"):
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename="../../x.txt")
    path = tmp_path / "letters.eml"
    path.write_bytes(msg.as_bytes())
    records = verify_pair(run_job, path, [b"", b"abc"])
    assert [r["file"] for r in records] == ["0001-x.txt.data", "0002-x.txt.data"]


def write_storage(path, tree):
    """Use Windows' independent structured-storage writer for a small MSG-like file."""
    if os.name != "nt":
        pytest.skip("Fixture writer requires Windows")
    handle = ct.c_void_p
    u32 = ct.c_ulong
    create = ct.OleDLL("ole32").StgCreateDocfile
    create.argtypes = (ct.c_wchar_p, u32, u32, ct.POINTER(handle))
    create.restype = ct.HRESULT
    mode = 0x12  # STGM_READWRITE | STGM_SHARE_EXCLUSIVE

    def method(obj, slot, ret, *types):
        vtbl = ct.cast(obj, ct.POINTER(ct.POINTER(handle))).contents
        return ct.WINFUNCTYPE(ret, handle, *types)(vtbl[slot])

    def populate(obj, parts):
        for key, data in parts.items():
            child = handle()
            # IStorage::CreateStorage and IStorage::CreateStream
            slot = 5 if isinstance(data, dict) else 3
            add = method(obj, slot, ct.HRESULT, ct.c_wchar_p, u32, u32, u32, ct.POINTER(handle))
            add(obj, key, mode, 0, 0, ct.byref(child))
            try:
                if isinstance(data, dict):
                    populate(child, data)
                else:
                    write = method(child, 4, ct.HRESULT, ct.c_void_p, u32, ct.POINTER(u32))
                    count = u32()
                    write(child, data, len(data), ct.byref(count))
                    assert count.value == len(data)
            finally:
                method(child, 2, u32)(child)

    root = handle()
    create(str(path), mode, 0, ct.byref(root))
    try:
        populate(root, tree)
    finally:
        method(root, 2, u32)(root)
    return path


def test_msg_direct_and_linked_parts(tmp_path, run_job, engines):
    data = bytes(range(128)) * 75
    path = write_storage(
        tmp_path / "agenda.bin",
        {
            "__properties_version1.0": bytes(32),
            "__substg1.0_0037001F": "Meeting 分析".encode("utf-16le"),
            "__substg1.0_0C1A001E": "José".encode("cp1252"),
            "__substg1.0_1000001F": "Discuss today's notes.".encode("utf-16le"),
            "__attach_version1.0_#00000000": {
                "__substg1.0_3707001F": "..\\été.bin".encode("utf-16le"),
                "__substg1.0_37010102": data,
            },
            "__attach_version1.0_#00000001": {"__substg1.0_370D001F": "never open".encode("utf-16le")},
        },
    )
    info = detect(path, engines)
    assert (
        info.fmt == "msg" and info.details["attachments"] == 1 and info.details["other_attachments"] == 1
    )
    text = Path(run_job(path, "document:txt").path).read_text("utf-8")
    assert "Meeting 分析" in text and "José" in text and "today's notes" in text
    (record,) = verify_pair(run_job, path, [data])
    assert record["file"] == "0001-été.bin.data"
    assert any("Skipped 1" in w for w in run_job(path, "attachments:json").warnings)


def test_msg_html_without_embedded_parts(tmp_path, engines, run_job):
    path = write_storage(
        tmp_path / "html.msg",
        {
            "__properties_version1.0": bytes(32),
            "__substg1.0_10130102": "<p>Café</p><script>omit</script>".encode(),
        },
    )
    info = detect(path, engines)
    assert not any(r.engine == "attachments" for r in registry.routes(info, engines))
    text = Path(run_job(path, "document:txt").path).read_text("utf-8")
    assert "Café" in text and "omit" not in text


def test_msg_rtf_only_rejected(tmp_path, run_job):
    path = write_storage(
        tmp_path / "rich.msg",
        {
            "__properties_version1.0": bytes(32),
            "__substg1.0_0037001E": b"Subject only",
            "__substg1.0_10090102": b"fixture",
        },
    )
    with pytest.raises(Problem, match="RTF-only"):
        run_job(path, "document:txt")


def test_xlsx_embedded_picture(tmp_path, run_job):
    import openpyxl
    from openpyxl.drawing.image import Image

    path = tmp_path / "book.xlsx"
    picture = factory.picture(tmp_path / "art.png")
    wb = openpyxl.Workbook()
    wb.active.add_image(Image(picture), "C4")
    wb.save(path)
    listing = json.loads(Path(run_job(path, "attachments:json").path).read_text("utf-8"))
    assert len(listing) == 1 and listing[0]["sha256"] == factory.sha(picture)
    with zipfile.ZipFile(run_job(path, "attachments:zip").path) as z:
        (name,) = z.namelist()
        assert name.endswith(".png") and z.read(name) == picture.read_bytes()


def test_embedded_image_fails_safely_if_absent(tmp_path, run_job):
    path = factory.slides(tmp_path / "without.pptx")
    with pytest.raises(Problem) as err:
        run_job(path, "attachments:json")
    assert err.value.code == "empty"
