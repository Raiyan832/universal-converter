"""Verify a trusted local build, isolated CLI and desktop workflows, and output content."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import wave
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from docx import Document
from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from converter import __version__
from scripts import portable_cache, portable_cases, source_info
from scripts.launcher_check import check as launch_gui
from scripts.verify_native import inspect_imports
from tests import factory


def check_inventory(root):
    provenance = json.loads((root / "build-info.json").read_text("utf-8"))
    assert provenance["version"] == __version__
    assert provenance["source_sha256"] == source_info.fingerprint(), "Run from the exact build sources."
    for folder in ("converter", "docs", "licenses"):

        def copied_files(base):
            return {
                f.relative_to(base): factory.sha(f)
                for f in base.rglob("*")
                if f.is_file()
                and f.suffix != ".pyc"
                and not set(f.parts).intersection({"__pycache__", ".pytest_cache", ".ruff_cache"})
            }

        assert copied_files(ROOT / folder) == copied_files(root / folder), folder
    for name in ("README.md", "LICENSE", "CONTRIBUTING.md", "THIRD_PARTY.md", "requirements.lock"):
        assert factory.sha(ROOT / name) == factory.sha(root / name), name
    packages = root / "runtime/Lib/site-packages"
    inventory = json.loads((root / "dependencies.json").read_text("utf-8"))
    specs = {
        line
        for line in (root / "requirements.lock").read_text("utf-8").splitlines()
        if line and not line.startswith("#")
    }
    assert specs and len(inventory) == len(specs)
    notices = set()
    for item in inventory:
        spec = f"{item['package']}=={item['version']} --hash=sha256:{item['wheel_sha256']}"
        specs.remove(spec)
        paths = [packages / path for path in item["notice_files"]]
        paths.extend(root / path for path in item["additional_notices"])
        assert paths, spec
        for path in paths:
            assert (
                path.resolve().is_relative_to(root.resolve()) and path.is_file() and path.stat().st_size
            ), path
        notices.update(paths)
    for name in (
        "README.md",
        "LICENSE",
        "docs/queue.png",
        "THIRD_PARTY.md",
        "docs/USER_GUIDE.md",
        "docs/DEVELOPER.md",
        "docs/FORMATS.md",
        "docs/ENGINEERING_REPORT.md",
        "runtime/LICENSE.txt",
    ):
        assert (root / name).stat().st_size, name
    return {
        **provenance,
        "wheel_count": len(inventory),
        "indexed_notice_files": len(notices),
        "bytecode": portable_cache.verify(root),
    }


def integrity(root, archive=None):
    seal = root / "SHA256SUMS.txt"
    if not seal.is_file():
        raise RuntimeError("Missing seal. Wait for scripts/build.py to finish.")
    entries = {}
    size = 0
    for line in seal.read_text("utf-8").splitlines():
        checksum, sep, name = line.partition("  ")
        assert sep and name not in entries and len(checksum) == 64
        entries[name] = checksum
    entries[seal.name] = factory.sha(seal)
    seen = set()
    for path in root.rglob("*"):
        assert not (path.is_symlink() or path.is_junction()), path
        if path.is_file():
            key = path.relative_to(root).as_posix()
            assert key in entries and factory.sha(path) == entries[key], key
            size += path.stat().st_size
            seen.add(key)
    assert seen == entries.keys(), sorted(set(entries) - seen)[:3]
    if archive:
        with zipfile.ZipFile(archive) as z:
            assert len(z.infolist()) == len(entries)
            for name, sha in entries.items():
                import hashlib

                with z.open("UniversalConverter/" + name) as member:
                    assert hashlib.file_digest(member, "sha256").hexdigest() == sha, name
        expected = factory.sha(archive) + "  " + archive.name
        assert archive.with_suffix(".zip.sha256").read_text("ascii").strip() == expected
    return {
        "bytes": size,
        "file_count": len(entries),
        "manifest_sha256": entries[seal.name],
        "archive_sha256": expected[:64] if archive else None,
    }


def fixture(work, root):
    tools = {program: root / "tools" / (program + ".exe") for program in ("ffmpeg", "ffprobe")}
    samples = {
        "page": factory.page(work / "Résumé 100% & テスト.doc"),
        "words": factory.write(work / "meeting.txt", factory.SPOKEN),
        "markdown": factory.write(work / "meeting notes.md", factory.MARKUP),
        "table": factory.write(work / "cafés.csv", factory.CSV),
        "movie": factory.video(tools, work / "bars.mkv", multi=True),
        "word": factory.rich_document(work / "annual report.docx"),
        "archive": factory.cpio(
            work / "readme.cpio", [("folder/data", factory.SPOKEN.encode()), ("empty", b"")]
        ),
    }
    samples.update(portable_cases.inputs(work, tools))
    (work / "samples.json").write_text(
        json.dumps({k: v.name for k, v in samples.items()}), encoding="utf-8"
    )
    return samples, tools


def verify_results(work, tools):
    data = json.loads((work / "results.json").read_text("utf-8"))
    files = {k: Path(p) for k, p in data.pop("results").items()}
    assert all(p.is_relative_to(work) and p.is_file() and p.stat().st_size for p in files.values())
    with Image.open(files["image:webp"]) as im:
        im.load()
        assert im.format == "WEBP" and im.size == (1200, 450)
    workbook = load_workbook(files["table:xlsx"], read_only=True)
    assert workbook.active["B3"].value == "東京"
    workbook.close()
    assert " ".join(files["ocr"].read_text("utf-8").split()) == " ".join(factory.PRINTED.split())
    assert "4729" in PdfReader(files["searchable"]).pages[0].extract_text()
    assert "Meeting notes" in [p.text for p in Document(files["doc"]).paragraphs]
    assert pq.read_table(files["data"]).column("city").to_pylist() == ["Montréal", "東京"]
    for key, expected in [("audio", {"audio"}), ("video:mp4", {"audio", "video"})]:
        meta = factory.probe(tools, files[key])
        assert {s["codec_type"] for s in meta["streams"]} >= expected
        assert 1.90 < float(meta["format"]["duration"]) < 2.20
        factory.ffmpeg(tools, "-xerror", "-i", files[key], "-f", "null", "-")
    for voice in ["windows", "neural"]:
        if voice in files:
            with wave.open(str(files[voice]), "rb") as f:
                assert 4 < f.getnframes() / f.getframerate() < 30
                assert np.max(np.abs(np.frombuffer(f.readframes(f.getnframes()), "<i2"))) > 500
    if "kokoro" in data["models"]["neural"]:
        assert "neural" in files
    if data["voices"]:
        assert "speech" in files, "No verified English narration available on this machine"
        transcript = json.loads(files["speech"].read_text("utf-8"))
        text = " ".join(c["text"] for c in transcript["segments"]).lower()
        assert "train" in text and "library" in text and transcript["metadata"]["device"] == "cpu", text
        assert transcript["segments"][0]["words"][0]["start"] >= 0
        story = factory.probe(tools, files["story"])
        assert {s["codec_type"] for s in story["streams"]} >= {"audio", "video"}
        assert 4 < float(story["format"]["duration"]) < 30
        from lxml import html

        timeline = html.fromstring(files["timeline"].read_bytes())
        assert not timeline.xpath("//script|//object|//iframe")
        for track in ("screen", "speech"):
            reading = " ".join(
                a.text_content() for a in timeline.xpath(f"//article[@data-track='{track}']")
            ).lower()
            assert "train" in reading and "library" in reading, (track, reading)
        assert timeline.xpath("//img[starts-with(@src,'data:image/jpeg;base64,')]")
    assert files["book"].read_bytes().startswith(b"!!8-Bit!!")
    assert files["book_text"].read_text("utf-8") == factory.SPOKEN
    if data["libarchive"]:
        with zipfile.ZipFile(files["archive"]) as z:
            assert z.read("folder/data") == factory.SPOKEN.encode() and z.read("empty") == b""
    if data["office"]:
        pdf = PdfReader(files["native"])
        assert len(pdf.pages) == 2
        assert "Apricots" in pdf.pages[0].extract_text() and "7831" in pdf.pages[1].extract_text()
    assert len(set(files.values())) == len(files), "Two results share a filename"
    data.update(portable_cases.check(work, files, tools))
    data["verified_outputs"] = sorted(files)
    return data


def exercise(root):
    with tempfile.TemporaryDirectory(prefix="uc-測試 & 50%-") as scratch:
        work = Path(scratch)
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("PYTHON", "QT_", "HF_", "CUDA", "UCONVERT_", "TESSDATA", "PANDOC"))
        }
        system = Path(env["SYSTEMROOT"])
        env.update(
            PATH=os.pathsep.join(map(str, (system / "System32", system))),
            HF_HOME=str(work / "empty"),
            HF_HUB_CACHE=str(work / "empty" / "hub"),
            UCONVERT_HOME=str(work / "userdata"),
            HF_HUB_OFFLINE="1",
            TEMP=str(work),
            TMP=str(work),
        )
        samples, tools = fixture(work, root)
        before = {k: factory.sha(path) for k, path in samples.items()}

        def run(*args, code=0):
            result = subprocess.run(
                list(map(str, args)),
                cwd=work,
                env=env,
                capture_output=True,
                timeout=420,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode != code:
                raise RuntimeError(
                    f"Exit {result.returncode} in {Path(args[0]).name}\n"
                    + result.stdout[-1800:]
                    + "\n"
                    + result.stderr[-1800:]
                )
            return result.stdout

        print("Opening the Windows launcher on a private desktop", flush=True)
        gui = launch_gui(root, work, env, samples["page"])
        cli = root / "uconvert.exe"
        assert run(cli, "--version").strip() == __version__
        detected = json.loads(run(cli, "inspect", samples["page"].name))
        assert "image:webp" in detected["routes"] and "ocr:txt" in detected["routes"]
        results = json.loads(
            run(
                cli,
                "convert",
                samples["page"].name,
                samples["words"].name,
                "-t",
                "image:png",
                "-o",
                "cli output",
                "--name",
                "A & B 50%",
                "--jobs",
                2,
                code=1,
            )
        )
        assert "error" in results[1] and "path" in results[0]
        image = Path(results[0]["path"])
        assert image.stem == "A & B 50%" and image.parent == work / "cli output"
        with Image.open(image) as png:
            assert png.format == "PNG" and png.size == (1200, 450)
        original = factory.sha(image)
        long_dir = work.joinpath(*["Long folder 名" * 4] * 6)
        long_dir.mkdir(parents=True)
        source = long_dir / samples["page"].name
        source.write_bytes(samples["page"].read_bytes())
        assert len(str(source)) > 260
        (next_file,) = json.loads(
            run(
                cli,
                "convert",
                source,
                "-t",
                "image:png",
                "-o",
                "cli output",
                "--name",
                "A & B 50%",
            )
        )
        duplicate = Path(next_file["path"])
        assert duplicate == image.with_stem("A & B 50% (2)")
        assert factory.sha(duplicate) == original == factory.sha(image)
        assert factory.sha(source) == before["page"]
        print("CLI verified. Running packaged Qt, model and codec checks.", flush=True)
        print(
            run(
                root / "runtime" / "python.exe",
                "-B",
                "-X",
                "utf8",
                ROOT / "scripts" / "portable_smoke.py",
            )
        )
        result = verify_results(work, tools)
        result["desktop_launcher"] = gui
        assert before == {k: factory.sha(path) for k, path in samples.items()}
        assert not list(work.rglob(".uconvert-*"))
        result["cli"] = [
            "version",
            "long input path",
            "non-overwriting duplicate output",
            "content detection",
            "mixed success and failure",
            "Unicode and shell punctuation",
        ]
        return result


def main():
    if not __debug__:
        raise RuntimeError("Run the verification script without -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    print("Checking the local build, notices and source identity", flush=True)
    initial = integrity(root)
    result = check_inventory(root)
    result["native_imports"] = inspect_imports(root)
    print("Exercising the build with Windows-only PATH and isolated caches", flush=True)
    result.update(exercise(root))
    print("Verifying manifest and any supplied archive after operations", flush=True)
    result.update(integrity(root, args.archive))
    assert result["manifest_sha256"] == initial["manifest_sha256"]
    assert result["source_sha256"] == source_info.fingerprint()
    result["verified_utc"] = datetime.now(tz=UTC).isoformat(timespec="seconds")
    report = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.report:
        args.report.write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
