"""Input classification, policy, worker isolation and persistence."""

from __future__ import annotations

import json
import shutil
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from converter import client, registry, safety
from converter.detect import detect
from converter.domain import Cancelled, Field, Problem, Request, Result, page_indices
from converter.journal import Journal
from converter.resources import ROOT, SecureRedirect

from .factory import picture, sha, tone, write


@pytest.mark.parametrize(
    "name,text,kind,fmt",
    [
        ("article", "# Title\n\ntext", "document", "md"),
        ("report.jpg", '{"name":"丁"}', "data", "json"),
        ("table", "a,b\nc,d\n", "table", "csv"),
        ("raw.txt", "WEBVTT\n\n00:00.500 --> 00:02.000\nHi\n", "subtitle", "vtt"),
        ("notes.rtf", r"{\rtf1\ansi Title}", "document", "rtf"),
        ("body", "<!DOCTYPE html><html><body>hello</body></html>", "document", "html"),
        ("note.cpp", "int main() { return 0; }\n", "text", "txt"),
        ("short.txt", "自然 • العربية • שלום", "text", "txt"),
    ],
)
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32"])
def test_text_structure(name, text, kind, fmt, encoding, tmp_path):
    item = detect(write(tmp_path / name, text, encoding), {})
    assert (item.kind, item.fmt) == (kind, fmt)
    assert item.details["encoding"] == encoding
    assert item.details["excerpt"] == text


def test_ambiguous_extension(tmp_path, ruled_pdf, multimedia):
    img = picture(tmp_path / "picture.pdf")
    pdf = shutil.copyfile(ruled_pdf, tmp_path / "full.mp3")
    wav = tone(tmp_path / "no-extension", 0.4)
    a, b, c = (detect(p, multimedia) for p in (img, pdf, wav))
    assert a.fmt == "png" and b.fmt == "pdf" and c.fmt == "wav"
    assert a.warnings and b.warnings
    assert b.details["pages"] == 3
    assert c.streams("audio")[0]["codec"] == "pcm_s16le"


@pytest.mark.parametrize(
    "data,code",
    [
        (b"", "invalid"),
        (b"\x7fELF\x00\x00", "unsupported"),
        (b"MZ\x90\x00", "unsupported"),
        (b"\x00asm\x00", "unsupported"),
        (b"\x00\xff\x01\x00", "unsupported"),
        (b"%PDF-1.7\ntruncated", "corrupt"),
        (b"PK\x03\x04bad", "corrupt"),
        (b"#EXTM3U\nfile.mp4", "protected"),
        (b"ffconcat version 1.0\nfile example", "protected"),
    ],
)
def test_unsafe_or_damaged_input(tmp_path, data, code):
    file = tmp_path / "mystery"
    file.write_bytes(data)
    with pytest.raises(Problem) as e:
        detect(file, {})
    assert e.value.code == code


def test_protected_documents(tmp_path):
    from pypdf import PdfWriter

    doc = PdfWriter()
    doc.add_blank_page(100, 100)
    doc.encrypt("fixture")
    file = tmp_path / "locked"
    doc.write(file)
    with pytest.raises(Problem) as e:
        detect(file, {})
    assert e.value.code == "encrypted"
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/encryption.xml", "<encryption/>")
    with pytest.raises(Problem) as e:
        detect(file, {})
    assert e.value.code == "protected"


def test_absent_adapter_and_ambiguous_direction(tmp_path, engines):
    wav = tone(tmp_path / "audio.mp3", 0.2)
    with pytest.raises(Problem) as e:
        detect(wav, {})
    assert e.value.code == "dependency"
    png = detect(picture(tmp_path / "input.png"), engines)
    missing = {**engines, "tesserocr": False}
    with pytest.raises(Problem) as e:
        registry.match(png, "ocr:txt", missing)
    assert e.value.code == "dependency"
    with pytest.raises(Problem) as e:
        registry.match(png, "pdf", engines)
    assert "ocr:pdf" in str(e.value) and "image-pdf:pdf" in str(e.value)
    with pytest.raises(Problem) as e:
        registry.match(png, "audio:mp3", engines)
    assert e.value.code == "direction"


def test_changed_source_keyboard_settings(tmp_path, engines):
    path = picture(tmp_path / "original.png")
    info = detect(path, engines)
    route = registry.match(info, "image:webp", engines)
    for options in ({"threads": 0}, {"quality": 101}, {"quality": False}, {"audio_stream": 2}):
        with pytest.raises(Problem) as e:
            registry.settings(info, route, engines, options)
        assert e.value.code == "settings"
    req = Request([info], "image:webp", str(tmp_path / "out"))
    assert Request.load(req.dump()) == req
    path.write_bytes(b"new content")
    with pytest.raises(Problem) as e:
        client.convert(req, engines)
    assert e.value.code == "changed"
    assert not list((tmp_path / "out").iterdir())


@pytest.mark.parametrize("value", [float("nan"), float("inf"), True, "2", -1, 150])
def test_field_range(value):
    with pytest.raises(Problem):
        Field("duration", "Seconds", 0.0, bounds=(0, 100)).validate(value)


def test_pages():
    assert page_indices("3, 1-2, 2", 4) == [2, 0, 1]
    assert page_indices("", 2) == [0, 1]
    for invalid in ("5", "2-1", "0-2", "1, 2-", "1...", "-1", "a", ","):
        with pytest.raises(Problem):
            page_indices(invalid, 4)


@pytest.mark.parametrize(
    "name", ["con", "nul.txt", "file.", "LPT2", "x\u202ey", "a/b", "..", "C:dir", "a\\b", "a?b"]
)
def test_reserved_names(name):
    with pytest.raises(Problem):
        safety.output_stem(name, "valid")
    with pytest.raises(Problem):
        safety.member_name(name if name != "a/b" else "/rooted/entry")


def test_collision_safe_concurrent_publication(tmp_path):
    original = write(tmp_path / "data.txt", "keep")

    def publish(i):
        return safety.publish(write(tmp_path / f"tmp{i}", str(i)), tmp_path, "data", "txt")

    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(publish, range(24)))
    assert original.read_text() == "keep"
    assert len(set(paths)) == len(paths)
    assert [int(p.read_text()) for p in paths] == list(range(24))
    assert len(safety.output_stem("🚀" * 200, "").encode("utf-16-le")) <= 414


def test_real_worker_collision_cancel_and_unicode(tmp_path, engines):
    src = picture(tmp_path / "植物 & 50% (review) Ω.png")
    before = sha(src)
    target = tmp_path / "测试 & %TEST%"
    info = client.inspect(src, engines)
    req = Request([info], "image:png", str(target))
    event = threading.Event()
    event.set()
    with pytest.raises(Cancelled):
        client.convert(req, engines, cancel=event)
    with ThreadPoolExecutor(3) as pool:
        jobs = list(pool.map(lambda _: client.convert(req, engines), range(3)))
    assert len({j.path for j in jobs}) == 3
    assert all(j.verification["width"] == 240 for j in jobs)
    assert sha(src) == before and not list(target.glob(".uconvert-*"))


def test_long_nested_path(tmp_path, engines):
    folder = tmp_path.joinpath(*["long path — segment" for _ in range(15)])
    folder.mkdir(parents=True)
    src = picture(folder / "extra long input.png")
    assert len(str(src)) > 260
    result = client.convert(Request([client.inspect(src, engines)], "image:jpg"), engines)
    assert Path(result.path).exists()
    assert result.verification["format"].lower() == "jpeg"


def test_journal_interruption_and_privacy(tmp_path):
    journal = Journal(tmp_path)
    info = detect(write(tmp_path / "note.txt", "private spoken passage"), {})
    opts = {
        "prompt": "private words",
        "pronounce": "private dictionary",
        "vocabulary": "private name",
        "threads": 3,
    }
    req = Request([info], "narrate:wav", str(tmp_path), options=opts)
    live, dead, completed = [journal.start(req) for i in range(3)]
    journal.state(dead, "Converting")
    journal.state(completed, "Completed", Result("test.wav", 12, 0.2))
    with closing(journal.db()) as db, db:
        db.execute("UPDATE jobs SET pid=? WHERE id=?", (2147483646, dead))
    journal.recover()
    rows = {j["id"]: j for j in journal.list()}
    assert rows[dead]["state"] == "Interrupted" and rows[live]["state"] == "Queued"
    assert rows[completed]["size"] == 12
    assert rows[live]["spec"]["options"] == {"threads": 3}
    assert "private" not in json.dumps(rows)
    journal.clear()
    assert [row["id"] for row in journal.list()] == [live]


def test_manifest_integrity_and_redirect_policy(tmp_path, monkeypatch):
    from converter import resources

    fake = tmp_path / "ocr/eng"
    fake.mkdir(parents=True)
    size = resources.model_files("ocr", "eng")["eng.traineddata"]["size"]
    with (fake / "eng.traineddata").open("wb") as f:
        f.truncate(size)
    monkeypatch.setattr(resources, "MANAGED", tmp_path)
    with pytest.raises(Problem) as e:
        resources.verified_model("ocr", "eng")
    assert e.value.code == "integrity"
    for uri in ("http://github.com/weights", "https://github.com.example.invalid/path", "file:///models"):
        with pytest.raises(Problem):
            SecureRedirect().redirect_request(None, None, 302, "", {}, uri)


def test_documentation_is_available():
    for name in ("README.md", "THIRD_PARTY.md", "docs/USER_GUIDE.md", "docs/FORMATS.md"):
        assert (ROOT / name).read_text(encoding="utf-8").strip()


def test_session_storage_preserves_damaged_files(tmp_path):
    file = tmp_path / "jobs.sqlite3"
    original = b"damaged journal. This might contain recoverable history."
    file.write_bytes(original)
    journal = Journal.for_desktop(tmp_path)
    assert journal.volatile
    journal.set("preferences", {"theme": "Dark"})
    assert journal.get("preferences") == {"theme": "Dark"}
    info = detect(write(tmp_path / "note.txt", "Hello from a temporary session"), {})
    req = Request([info], "document:pdf", str(tmp_path))
    job = journal.start(req)
    assert journal.list()[0]["id"] == job
    assert not Journal.for_desktop(tmp_path).list()
    assert file.read_bytes() == original
    assert list(tmp_path.glob("jobs.sqlite3*")) == [file]


def test_partial_journal_and_preference_recovery(tmp_path):
    from converter.ui.jobs import PREFERENCES, preferences

    journal = Journal.for_desktop(tmp_path)
    assert not journal.volatile and preferences(journal) == PREFERENCES
    info = detect(write(tmp_path / "note.txt", "Retain the good conversion"), {})
    req = Request([info], "document:pdf", str(tmp_path))
    first, second, third = journal.start_many([req, req, req])
    with closing(journal.db()) as db, db:
        db.execute("UPDATE jobs SET spec='[bad' WHERE id=?", (first,))
        db.execute("UPDATE jobs SET finished=1e300 WHERE id=?", (second,))
        db.execute("INSERT INTO prefs(name,value) VALUES ('preferences','{} {')")
    recovered = Journal.for_desktop(tmp_path)
    assert not recovered.volatile and not preferences(recovered)["history"]
    assert [j["id"] for j in recovered.list()] == [third] and recovered.skipped_records == 2
    recovered.set(
        "preferences",
        {
            "workers": -3,
            "threads": 1000,
            "directory": ["x"],
            "history": "Yes",
            "theme": "Dark",
            "timeout": 15,
        },
    )
    assert preferences(recovered) == {**PREFERENCES, "theme": "Dark", "timeout": 15, "history": False}
    recovered.set("preferences", "should be an object")
    assert preferences(recovered) == {**PREFERENCES, "history": False}
    recovered.set("preferences", {"theme": "Blue", "history": False, "workers": 1})
    assert preferences(recovered) == {**PREFERENCES, "history": False, "workers": 1}
    recovered.set("preferences", {"workers": 2})
    assert preferences(recovered) == PREFERENCES and not recovered.invalid_preferences
