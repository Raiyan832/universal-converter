"""Actual CLI requests and model storage safeguards using temporary data."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
from PIL import Image

from converter import client, neural, resources
from converter.domain import Cancelled, Problem

from . import factory


def cli(*args, code=0, data=None):
    env = dict(os.environ)
    if data:
        env.update(
            UCONVERT_HOME=str(data), HF_HOME=str(data / "empty"), HF_HUB_CACHE=str(data / "empty" / "hub")
        )
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "converter", *map(str, args)],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert proc.returncode == code, (proc.stdout[-500:], proc.stderr[-900:])
    assert "Traceback" not in proc.stderr
    return json.loads(proc.stdout), proc.stderr


@pytest.mark.parametrize("bad", ["quality=NaN", "threads=1e800", "quality=-Infinity", "threads", "=22"])
def test_bad_settings_structured_error(bad):
    assert (
        cli("convert", "absent", "--to", "image:jpg", "--set", bad, code=1)[0]["category"] == "settings"
    )


@pytest.mark.parametrize("layout", ["{bad", "{}", "null", "[1]", '{"fps":NaN}'])
def test_invalid_layout(layout):
    assert cli("inspect", "absent", "--raw", layout, code=1)[0]["category"] == "settings"


def test_cli_outputs_and_concurrent_collision(tmp_path):
    image = factory.picture(tmp_path / "A & B 50% 東京.bin")
    before = factory.sha(image)
    table = factory.write(tmp_path / "data.csv", factory.CSV)
    declared, _ = cli("inspect", image, "--route", "image:webp")
    assert any(field["key"] == "quality" for field in declared)
    results, progress = cli(
        "convert",
        image,
        table,
        image,
        "--jobs",
        3,
        "--progress",
        "-t",
        "image:webp",
        "--name",
        "export",
        "--set",
        "width=120",
        "--set",
        "quality=92",
        "-o",
        tmp_path / "結果",
        code=1,
    )
    assert len(results) == 3 and results[1]["category"] == "direction"
    assert "100%" in progress
    paths = {Path(result["path"]) for result in (results[0], results[2])}
    assert len(paths) == 2
    for path in paths:
        with Image.open(path) as im:
            assert im.format == "WEBP" and im.size == (120, 80)
    assert factory.sha(image) == before


def test_model_list_and_verify(tmp_path):
    data, _ = cli("models", "ocr", data=tmp_path)
    assert set(data["available"]) == {"ocr"} and "eng" in data["available"]["ocr"]
    error, _ = cli("models", "whisper", "../fake", "--verify", code=1, data=tmp_path)
    assert error["category"] == "dependency"
    if "eng" in data["installed"]["ocr"]:
        result, _ = cli("models", "ocr", "eng", "--verify", data=tmp_path)
        assert (Path(result["verified"]) / "eng.traineddata").is_file()


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root = tmp_path / "models"
    monkeypatch.setattr(resources, "MANAGED", root)
    monkeypatch.setattr(neural, "MANAGED", root)
    return root


def test_reject_unknown_pack_before_staging(storage):
    for family, name in [("ocr", "../eng"), ("unknown", "base"), ("neural", "..")]:
        with pytest.raises(Problem, match="Unknown"):
            client.call("install", dict(kind=family, name=name))
    assert not storage.exists()


def test_cancellation_before_install(storage):
    import threading

    event = threading.Event()
    event.set()
    with pytest.raises(Cancelled):
        client.call("install", {"kind": "ocr", "name": "eng"}, cancel=event)
    assert not list(storage.rglob(".install-*"))
    assert not (storage / "ocr" / "eng").exists()


def test_wrong_digest_rejected_and_only_known_files_removed(storage):
    model = storage / "ocr" / "eng"
    model.mkdir(parents=True)
    with (model / "eng.traineddata").open("wb") as f:
        f.truncate(resources.model_files("ocr", "eng")["eng.traineddata"]["size"])
    note = factory.write(model / "notes.txt", "keep me")
    with pytest.raises(Problem) as err:
        resources.verified_model("ocr", "eng")
    assert err.value.code == "integrity"
    resources.uninstall("ocr", "eng")
    assert note.read_text() == "keep me" and sorted(model.iterdir()) == [note]


def test_neural_incomplete_copy_cannot_mask_bundled_pack(storage):
    folder = storage / "neural" / "diarization"
    folder.mkdir(parents=True)
    (folder / ".ready").touch()
    (folder / "model.onnx").touch()
    if (neural.BUNDLED / "neural" / "diarization" / ".ready").is_file():
        assert neural.locate("diarization", verify=True) == neural.BUNDLED / "neural" / "diarization"
    else:
        with pytest.raises(Problem, match="Incomplete"):
            neural.locate("diarization", verify=True)
    note = factory.write(folder / "notes.txt", "untouched")
    (folder / "user folder").mkdir()
    neural.remove("diarization")
    assert note.is_file() and (folder / "user folder").is_dir()
    assert not (folder / "model.onnx").exists()


def test_neural_extraction_only_model_data(tmp_path):
    inp = tmp_path / "pack.tar.bz2"
    target = tmp_path / "out"
    target.mkdir()
    with tarfile.open(inp, "w:bz2") as tf:
        for name in [
            "package/model.onnx",
            "package/lexicon-test.py",
            "package/README.md",
            "package/run.cmd",
        ]:
            info = tarfile.TarInfo(name)
            info.size = 4
            tf.addfile(info, io.BytesIO(b"data"))
    neural.unpack("kokoro", inp, target)
    assert {p.name for p in target.iterdir()} == {"README.md", "model.onnx"}


def test_model_redirect_host_allowlist():
    redirect = resources.SecureRedirect()
    for url in ("https://elsewhere.invalid/weights", "http://github.com/pack", "file:///pack"):
        with pytest.raises(Problem):
            redirect.redirect_request(None, None, 302, "", {}, url)


def test_neural_preparation_from_real_offline_cache(storage):
    cache = resources.ROOT / "build" / "cache"
    if not all((cache / Path(url).name).exists() for url, _, _ in neural.PACKS["diarization"]):
        pytest.skip("Pinned release assets not cached locally")
    neural.prepare("diarization", root=storage, cache=cache)
    assert neural.locate("diarization", True) == storage / "neural" / "diarization"
    neural.remove("diarization")
    assert not (storage / "neural" / "diarization").exists()
