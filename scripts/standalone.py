"""Wrap a trusted portable ZIP and its checksum in a Windows x64 launcher."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
OFFSET = 128 * 1024
PREFIX = "UniversalConverter/"
DEFAULT_ZIP = ROOT / "dist" / "UniversalConverter-win64-1.0.0.zip"
DEFAULT_EXE = ROOT / "dist" / "Windows-x64" / "Universal Converter.exe"


def inspect_archive(archive: Path):
    """Read the package metadata without extracting or running any binaries."""
    sidecar = archive.with_suffix(".zip.sha256")
    expected = sidecar.read_text("ascii").strip().split("  ", 1)
    if len(expected) != 2 or expected[1] != archive.name or not re.fullmatch("[0-9a-f]{64}", expected[0]):
        raise ValueError("Invalid ZIP checksum or filename")
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected[0]:
            raise ValueError("ZIP checksum mismatch")
    with zipfile.ZipFile(archive) as z:
        paths = {}
        names = set()
        for item in z.infolist():
            path = item.filename.removeprefix(PREFIX)
            parts = PurePosixPath(path).parts
            if (
                not item.filename.startswith(PREFIX)
                or not parts
                or PurePosixPath(path).is_absolute()
                or path != "/".join(parts)
                or any(part in {".", ".."} or part.endswith((" ", ".")) for part in parts)
                or re.search(r'[\\:\x00-\x1f"*?<>|]', path)
                or path.casefold() in names
                or item.is_dir()
                or item.flag_bits & 1
            ):
                raise ValueError(f"Unexpected ZIP member {item.filename!r}")
            names.add(path.casefold())
            paths[path] = item
        required = {
            "SHA256SUMS.txt",
            "build-info.json",
            "converter.ico",
            "LICENSE",
            "README.md",
            "docs/USER_GUIDE.md",
            "THIRD_PARTY.md",
            "runtime/python.exe",
            "runtime/pythonw.exe",
            "runtime/python3.dll",
            "runtime/python312.dll",
            "runtime/python312._pth",
            "converter/__main__.py",
            "converter/__init__.py",
            "converter/ui/app.py",
            "converter/resources.py",
            "uconvert.exe",
            "Universal Converter.exe",
        }
        if missing := required - paths.keys():
            raise ValueError("Incomplete build: " + ", ".join(sorted(missing)))
        manifest = z.read(paths["SHA256SUMS.txt"])
        version = json.loads(z.read(paths["build-info.json"]))["version"]
        if not re.fullmatch(r"\d+\.\d+\.\d+", version, flags=re.ASCII):
            raise ValueError("Unexpected version")
        inventory = {"SHA256SUMS.txt"}
        for line in manifest.decode("utf-8").splitlines():
            digest, _, name = line.partition("  ")
            if not re.fullmatch("[a-f0-9]{64}", digest) or name in inventory or name not in paths:
                raise ValueError("Malformed package manifest")
            with z.open(paths[name]) as member:
                if hashlib.file_digest(member, "sha256").hexdigest() != digest:
                    raise ValueError(f"Content differs from the manifest: {name}")
            inventory.add(name)
        if inventory != paths.keys():
            raise ValueError("Package includes files outside the manifest")
        total = sum(i.file_size for i in paths.values())
        constants = f"""internal static class Build {{
    internal const string Version = "{version}";
    internal const string ZipHash = "{expected[0]}";
    internal const string ManifestHash = "{hashlib.sha256(manifest).hexdigest()}";
    internal const long Offset = {OFFSET}L, Length = {archive.stat().st_size}L, Expanded = {total}L;
    internal const int Count = {len(paths)}, ManifestLength = {len(manifest)}, MaxRelative = {max(map(len, paths))};
}}"""
        return constants, z.read(paths["converter.ico"]), expected[0]


def build(archive: Path, output: Path):
    sidecar = output.with_suffix(".exe.sha256")
    if output.suffix.lower() != ".exe" or output.exists() or sidecar.exists():
        raise ValueError("Choose an unused EXE and checksum path")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise FileNotFoundError("Missing the Windows x64 .NET Framework C# compiler")
    constants, icon, expected = inspect_archive(archive)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        (work / "Values.cs").write_text(constants, encoding="ascii")
        (work / "app.ico").write_bytes(icon)
        exe = work / output.name
        subprocess.run(
            [
                str(compiler),
                "/nologo",
                "/target:winexe",
                "/platform:x64",
                "/optimize+",
                "/warnaserror+",
                "/debug-",
                "/r:System.Windows.Forms.dll",
                "/r:System.Drawing.dll",
                "/r:System.IO.Compression.dll",
                "/win32manifest:" + str(ROOT / "packaging/Standalone.manifest"),
                "/win32icon:app.ico",
                "/out:" + exe.name,
                "Values.cs",
                str(ROOT / "packaging/Standalone.cs"),
            ],
            cwd=work,
            check=True,
        )
        header = exe.read_bytes()
        pe = struct.unpack_from("<I", header, 0x3C)[0]
        if (
            len(header) > OFFSET
            or header[pe : pe + 6] != b"PE\0\0\x64\x86"
            or struct.unpack_from("<H", header, pe + 24 + 68)[0] != 2
        ):
            raise ValueError("Unexpected launcher format or size")
        padding = bytes(OFFSET - len(header))
        checksum = hashlib.sha256(header + padding)
        embedded = hashlib.sha256()
        with exe.open("ab") as dest, archive.open("rb") as src:
            dest.write(padding)
            while chunk := src.read(2 * 1024 * 1024):
                embedded.update(chunk)
                checksum.update(chunk)
                dest.write(chunk)
        if embedded.hexdigest() != expected:
            raise ValueError("ZIP changed during packaging")
        exe.rename(output)
        with sidecar.open("x", encoding="ascii", newline="\n") as report:
            report.write(f"{checksum.hexdigest()}  {output.name}\n")
        print(output)
        print(f"SHA-256 {checksum.hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=DEFAULT_ZIP)
    parser.add_argument("--output", type=Path, default=DEFAULT_EXE)
    args = parser.parse_args()
    build(args.archive.resolve(strict=True), args.output.resolve())
