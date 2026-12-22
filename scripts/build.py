"""Build a portable, isolated Windows x64 application from pinned wheel installs."""

from __future__ import annotations

import argparse
import importlib.metadata as md
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import portable_cache
from prepare_models import prepare, prepare_neural
from prepare_tools import FF_HASH, office_excluded, verify_office
from research_assets import digest
from source_info import fingerprint

from converter import __version__
from converter.resources import ASSETS, executable


def copy(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_python(out):
    source = Path(sys.base_prefix)
    for name in (
        "python.exe",
        "pythonw.exe",
        "python3.dll",
        "python312.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "LICENSE.txt",
    ):
        copy(source / name, out / name)
    shutil.copytree(
        source / "DLLs",
        out / "DLLs",
        ignore=shutil.ignore_patterns("*.pdb", "_test*", "tcl*", "tk*", "_tkinter*"),
    )
    ignore = shutil.ignore_patterns(
        "__pycache__",
        "site-packages",
        "test",
        "tests",
        "idlelib",
        "tkinter",
        "turtledemo",
        "ensurepip",
        "venv",
        "*.pyc",
    )
    shutil.copytree(source / "Lib", out / "Lib", ignore=ignore)
    (out / "python312._pth").write_text(".\nDLLs\nLib\nLib/site-packages\n..\n", encoding="ascii")


def needed(path):
    if (
        path.suffix.lower() in {".pyc", ".pyi", ".lib", ".h", ".hpp", ".pdb"}
        or "__pycache__" in path.parts
    ):
        return False
    if "tests" in path.parts and ".dist-info" not in str(path):
        return False
    if path.parts[0] == "PySide6":
        if path.name.lower() == "qpdf.dll":
            # QtPdf is not deployed. All document rendering goes through PDFium.
            return False
        if len(path.parts) == 2:
            return (
                path.suffix in {".py", ".json"}
                or path.name
                in {
                    "QtCore.pyd",
                    "QtGui.pyd",
                    "QtWidgets.pyd",
                    "QtSvg.pyd",
                    "Qt6Core.dll",
                    "Qt6Gui.dll",
                    "Qt6Widgets.dll",
                    "Qt6Svg.dll",
                    "Qt6Network.dll",
                    "pyside6.abi3.dll",
                }
                or path.name.startswith(("msvcp140", "vcruntime140"))
            )
        return path.parts[1] == "plugins" and path.parts[2] in {
            "platforms",
            "iconengines",
            "imageformats",
            "styles",
        }
    return True


# Several wheels ship a commercial reference or no text. Keep the open-source
# terms alongside the wheel notices, indexed relative to the application root.
EXTRA_NOTICES = {
    "av": ("LGPL-3.0", "GPL-3.0"),
    "ctranslate2": ("CTranslate2",),
    "faster-whisper": ("Whisper", "Silero-VAD"),
    "pillow-heif": ("GPL-2.0", "LGPL-3.0", "GPL-3.0"),
    "pypandoc-binary": ("GPL-2.0",),
    "pyside6-essentials": ("LGPL-3.0", "GPL-3.0", "GPL-2.0"),
    "rawpy": ("LGPL-2.1",),
    "sherpa-onnx": ("sherpa-onnx",),
    "sherpa-onnx-core": ("sherpa-onnx",),
    "shiboken6": ("LGPL-3.0", "GPL-3.0", "GPL-2.0"),
    "tokenizers": ("Apache-2.0",),
}


def copy_packages(out):
    import base64

    packages = out / "runtime" / "Lib" / "site-packages"
    inventory = []
    for line in (ROOT / "requirements.lock").read_text().splitlines():
        if line.startswith("#") or not line:
            continue
        spec, sha = line.split(" --hash=sha256:")
        name, version = spec.split("==")
        dist = md.distribution(name)
        if dist.version != version:
            raise SystemExit(f"Need {spec}, found {dist.version}. Recreate the build environment.")
        licenses = []
        for resource in dist.files:
            relative = Path(resource)
            if ".." in relative.parts or relative.is_absolute() or not needed(relative):
                continue
            source = Path(dist.locate_file(resource))
            if not source.is_file():
                raise RuntimeError(f"Missing wheel member: {relative}")
            if resource.hash and resource.hash.mode == "sha256":
                actual = base64.urlsafe_b64encode(bytes.fromhex(digest(source))).rstrip(b"=").decode()
                if actual != resource.hash.value:
                    raise RuntimeError(f"Installed file differs from wheel RECORD: {relative}")
            copy(source, packages / relative)
            if any(
                word in str(relative).lower()
                for word in ("license", "licence", "copying", "notice", "copyright", "authors")
            ):
                licenses.append(relative.as_posix())
        supplemental = [f"licenses/{item}.txt" for item in EXTRA_NOTICES.get(name, ())]
        if not (licenses or supplemental) or not all((out / item).is_file() for item in supplemental):
            raise RuntimeError(f"Review missing license notices for {spec}")
        meta = dist.metadata
        lic = (
            meta.get("License-Expression")
            or meta.get("License")
            or ", ".join(
                c.split(" :: ")[-1] for c in meta.get_all("Classifier", []) if c.startswith("License ::")
            )
        )
        inventory.append(
            {
                "package": name,
                "version": version,
                "wheel_sha256": sha,
                "declared_license": (lic or "See project and included notices").splitlines()[0][:200],
                "upstream": f"https://pypi.org/project/{name}/{version}/",
                "notice_files": sorted(licenses),
                "additional_notices": supplemental,
            }
        )
    (out / "dependencies.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    print("Verified wheel records for", len(inventory), "packages", flush=True)


def launchers(out):
    import resvg_py
    from PIL import Image

    png = resvg_py.svg_to_bytes(svg_string=(ASSETS / "mark.svg").read_text(), width=256, height=256)
    ico = out / "converter.ico"
    Image.open(io.BytesIO(png)).save(ico, sizes=[(x, x) for x in (16, 24, 32, 48, 64, 128, 256)])
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    for binary, flags in [
        ("Universal Converter.exe", ["/target:winexe"]),
        ("uconvert.exe", ["/target:exe", "/define:CONSOLE"]),
    ]:
        subprocess.run(
            [
                str(compiler),
                "/nologo",
                "/optimize+",
                "/platform:x64",
                *flags,
                "/r:System.Windows.Forms.dll",
                "/win32icon:" + str(ico),
                "/out:" + str(out / binary),
                str(ROOT / "packaging" / "Launcher.cs"),
            ],
            creationflags=subprocess.CREATE_NO_WINDOW,
            check=True,
        )


def copy_models(out, voices=False, speakers=True):
    target = out / "models"
    for language in ("eng", "spa", "deu", "fra", "osd"):
        prepare("ocr", language, target, offline=True)
    prepare("whisper", "base", target, offline=True)
    for key, include in [("diarization", speakers), ("kokoro", voices)]:
        if not include:
            continue
        prepare_neural(key, target, offline=True)


def ffmpeg(out, allow_local):
    for name in ("ffmpeg", "ffprobe"):
        file = Path(executable(name))
        if not file.is_file():
            raise SystemExit(
                f"Missing {name}. Supply the approved FFmpeg build on PATH or use --external-ffmpeg."
            )
        if digest(file) != FF_HASH[name] and not allow_local:
            raise SystemExit(
                f"Unexpected {name} hash. Review your build, then specify --local-ffmpeg to allow it."
            )
        copy(file, out / "tools" / file.name)
    for doc in ("LICENSE", "README.txt"):
        src = next(
            (base / doc for base in [file.parent.parent, file.parent] if (base / doc).is_file()), None
        )
        if src is None:
            raise SystemExit(
                f"Missing FFmpeg {doc}. Keep the distribution's notices beside the bin folder."
            )
        copy(src, out / "licenses" / f"FFmpeg-{src.stem}.txt")


def copy_archive_reader(out):
    from prepare_archive import DEST, verify

    verify()
    target = out / "tools" / "libarchive"
    for name in ("archive.dll", "COPYING.txt", "ZLIB.txt", "build.json"):
        copy(DEST / name, target / name)
    verify(target)


def copy_office(out):
    source = ROOT / "tools" / "LibreOffice"
    target = out / "tools" / "LibreOffice"

    def exclude(path, names):
        relative = Path(path).relative_to(source)
        return {name for name in names if office_excluded(relative / name)}

    shutil.copytree(source, target, ignore=exclude)
    verify_office(target)


def copy_sources(out):
    ignore = shutil.ignore_patterns("*.pyc", "__pycache__", ".pytest_cache", ".ruff_cache")
    for name in ("converter", "docs", "licenses"):
        if (ROOT / name).exists():
            shutil.copytree(ROOT / name, out / name, ignore=ignore, dirs_exist_ok=True)
    for name in ("README.md", "LICENSE", "CONTRIBUTING.md", "THIRD_PARTY.md", "requirements.lock"):
        if (ROOT / name).exists():
            copy(ROOT / name, out / name)


def seal(root):
    target = root / "SHA256SUMS.txt"
    with target.open("w", encoding="utf-8", newline="\n") as f:
        for path in sorted(root.rglob("*")):
            if path.is_file() and path != target:
                f.write(f"{digest(path)}  {path.relative_to(root).as_posix()}\n")


def archive(out):
    destination = out.parent / (out.name + "-win64-" + __version__ + ".zip")
    print("Compressing", destination, flush=True)
    with zipfile.ZipFile(
        destination, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True
    ) as z:
        for path in sorted(out.rglob("*")):
            if path.is_file():
                z.write(path, "UniversalConverter/" + path.relative_to(out).as_posix())
    with zipfile.ZipFile(destination) as z:
        if (bad := z.testzip()) is not None:
            raise RuntimeError(f"Invalid ZIP member {bad}")
    destination.with_suffix(".zip.sha256").write_text(
        digest(destination) + "  " + destination.name + "\n", encoding="ascii"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "UniversalConverter")
    parser.add_argument("--office", action="store_true")
    parser.add_argument("--voices", action="store_true")
    parser.add_argument("--archives", action="store_true")
    parser.add_argument("--no-speakers", action="store_true")
    parser.add_argument("--zip", action="store_true")
    parser.add_argument("--local-ffmpeg", action="store_true")
    parser.add_argument("--external-ffmpeg", action="store_true")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12) or os.name != "nt" or sys.maxsize < 2**32:
        raise SystemExit("This portable build targets Windows x64 CPython 3.12.")
    starting_source = fingerprint()
    out = args.output.resolve()
    if out.exists():
        raise SystemExit(
            "Output already exists. Use a fresh --output directory to keep existing builds safe."
        )
    out.mkdir(parents=True)
    print("Creating", out, flush=True)
    launchers(out)
    copy_sources(out)
    copy_python(out / "runtime")
    copy_packages(out)
    print("Prepared", portable_cache.prepare(out), "checked Python caches", flush=True)
    copy_models(out, args.voices, not args.no_speakers)
    if not args.external_ffmpeg:
        ffmpeg(out, args.local_ffmpeg)
    if args.archives:
        copy_archive_reader(out)
    if args.office:
        print("Including private LibreOffice", flush=True)
        copy_office(out)
    subprocess.run([str(out / "uconvert.exe"), "--version"], check=True, cwd=out)
    if starting_source != fingerprint():
        raise RuntimeError("Source changed during packaging. Build again to a fresh directory.")
    provenance = dict(
        version=__version__, python=platform.python_version(), source_sha256=starting_source
    )
    (out / "build-info.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    seal(out)
    if args.zip:
        archive(out)
    print(out / "Universal Converter.exe")


if __name__ == "__main__":
    main()
