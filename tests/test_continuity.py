"""Reproducible recovery after a stopped command, without committing local logs."""

import json
from xml.etree.ElementTree import ParseError

import pytest

from scripts import qa, source_info


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(source_info, "RUNS", tmp_path / "private")
    monkeypatch.setattr(source_info, "RECORDS", tmp_path / "records")
    return tmp_path


def test_source_and_fingerprint(tmp_path, monkeypatch):
    source_info.check_source()
    assert len(source_info.fingerprint()) == 64
    monkeypatch.setattr(source_info, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="Missing or empty"):
        source_info.check_source()


def test_interrupted_recovery_and_privacy(storage):
    run = qa.begin("sample")
    xml = source_info.RUNS / (run + ".xml")
    xml.write_text("<testsuites>")
    with pytest.raises(ParseError):
        qa.finish(run)
    assert not source_info.RECORDS.exists()
    xml.write_text("""<testsuites><testsuite time="3.4567" hostname="private-host">
        <testcase classname="tests.print" name="demo[private]"/>
        <testcase classname="tests.print" name="test_failure[private]"><failure>private</failure></testcase>
        <testcase classname="tests.more" name="test_error"><error message="private"/></testcase>
        <testcase classname="tests.more" name="test_skip"><skipped/></testcase>
        </testsuite></testsuites>""")
    report = qa.finish(run)
    assert not report["source_changed"] and report["pytest_exit"] is None
    assert report["seconds"] == 3.457
    assert report["counts"] == {"passed": 1, "failure": 1, "error": 1, "skipped": 1}
    data = (source_info.RECORDS / "sample.json").read_text()
    assert "private" not in data and json.loads(data) == report
    assert not list(source_info.RUNS.glob("*.pending.json"))


def test_changed_source_and_invalid_labels(storage, monkeypatch):
    for target in ("../unsafe", "X", "a.b", r"local\file"):
        with pytest.raises(ValueError):
            qa.begin(target)
        with pytest.raises(ValueError):
            qa.finish(target)
    run = qa.begin("timing")
    (source_info.RUNS / (run + ".xml")).write_text('<testsuite><testcase name="ok"/></testsuite>')
    monkeypatch.setattr(source_info, "fingerprint", lambda: "0" * 64)
    report = qa.finish(run, 0)
    assert report["source_changed"] and report["source_at_end"] == "0" * 64


@pytest.mark.parametrize(
    "name",
    [
        "build/trace.txt",
        "development/internal/notes.md",
        "AGENTS.md",
        "tests/AGENTS.md",
        "docs/report.json",
        "docs/other.png",
        ".github/workflows/publish.yml",
        "converter/../private.py",
        "tests/data.exe",
        "models/model.json",
        "docs/logs.log",
        "tests/.env/note.txt",
        "../file.md",
        "tests\\file.py",
        "converter/logo.jpg",
    ],
)
def test_source_export_rejects_unexpected_entries(name):
    from scripts import source_archive as source

    with pytest.raises(ValueError):
        source.validate_name(name)


def test_published_source_includes_license_and_standalone_build():
    from scripts import source_archive

    for name in ("LICENSE", "docs/queue.png", "packaging/Standalone.cs", "scripts/standalone.py"):
        source_archive.validate_name(name)
        assert name in source_info.REQUIRED
        assert (source_info.ROOT / name).is_file()


def test_portable_source_preserves_blob_bytes(tmp_path, monkeypatch):
    import zipfile

    from scripts import source_archive as source

    revision = "b" * 40
    fixture = {
        "README.md": b"# Converter\r\n",
        "tests/測試.py": "print('hello')\n".encode(),
    }
    tree = {name: source.git_blob(body, revision) for name, body in fixture.items()}

    def fake_git(*args, data=None):
        if args[0] == "show":
            return b"1776300110\n"
        assert args[:2] == ("cat-file", "--batch")
        return b"".join(
            f"{tree[name]} blob {len(body)}\n".encode() + body + b"\n"
            for name, body in sorted(fixture.items())
        )

    monkeypatch.setattr(source, "git", fake_git)
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    for path in (a, b):
        source.write_zip(path, revision, tree)
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a, "a") as z:
        z.writestr("extra", b"unexpected")
    with pytest.raises(ValueError, match="extra"):
        source.verify(a, revision, tree)
    with pytest.raises(ValueError, match="revision"):
        source.verify(b, "a" * 40, tree)
    with pytest.raises(ValueError, match="differs"):
        source.verify(b, revision, {**tree, "README.md": "0" * 40})


def test_format_evidence_only_for_successful_public_cases(storage):
    run = qa.begin("sample")
    (source_info.RUNS / (run + ".xml")).write_text("""<testsuite>
        <testcase classname="tests.test_media" name="test_audio_containers[wav]"/>
        <testcase classname="tests.test_media" name="test_audio_containers[mp3]"><skipped/></testcase>
        <testcase classname="tests.test_media" name="test_audio_containers[flac]"><failure/></testcase>
        <testcase classname="tests.test_media" name="test_audio_containers[private path.txt]"/>
        <testcase classname="tests.test_unknown" name="test_audio_containers[txt]"/>
        <testcase classname="tests.test_archives" name="test_roundtrip_ordinary_files[tar.gz]"/>
        </testsuite>""")
    report = qa.finish(run, 1)
    assert report["passed_format_cases"] == {"audio_export": ["wav"], "archive_roundtrip": ["tar.gz"]}
