"""Provision pinned native tools for the Windows builder, without a global install."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

from research_assets import CACHE, digest, fetch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from converter.resources import executable

FF_HASH = {
    "ffmpeg": "589e50b766d251afdf181dd664d40bd94407e200b019989fd7468c7d118a28d0",
    "ffprobe": "02264dfa4f56baaa31e443ece8aa16d397f6b008200e7fd184d22b9009e75fd3",
}
FF_BASE = "ffmpeg-9.0.2-full_build"
FF_URL = f"https://github.com/GyanD/codexffmpeg/releases/download/9.0.2/{FF_BASE}.zip"
FF_ZIP = "759d0a9831c436a0eb331ad36f236c06cb04aaa0005da46571f0e9d3d9206f6b"
OFFICE_TREE = "e1766203b33ca67ef5fea8b6b86ebc6a4c236217175603504e39d05b3a2cd5b5"


def office_excluded(relative):
    """Omit unused extensions and local run artifacts only when staging Office."""
    return (
        relative.parts[:2] == ("share", "extensions")
        or "__pycache__" in relative.parts
        or relative.suffix.lower() in {".pyc", ".pyo", ".dmp"}
        or relative.name.startswith(".~lock.")
    )


def verify_office(folder, *, staging=False):
    """Check the pristine MSI payload. The finished package must match exactly."""
    h = hashlib.sha256()
    for path in sorted(folder.rglob("*"), key=lambda p: p.as_posix()):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Unexpected link in private Office tree")
        if staging and office_excluded(path.relative_to(folder)):
            continue
        if path.is_file():
            h.update(f"{digest(path)}  {path.relative_to(folder).as_posix()}\n".encode())
    if h.hexdigest() != OFFICE_TREE:
        raise ValueError(
            "Private Office files differ from the pinned release. Extract to a fresh location."
        )


def ensure_ffmpeg(online=False):
    folder = ROOT / "tools" / "ffmpeg"
    pair = [Path(executable(name)) for name in FF_HASH]
    if (
        all(p.is_file() and digest(p) == FF_HASH[key] for key, p in zip(FF_HASH, pair, strict=True))
        and pair[0].parent == pair[1].parent
        and all((pair[0].parent.parent / doc).is_file() for doc in ("LICENSE", "README.txt"))
    ):
        print("Verified FFmpeg and FFprobe", pair[0].parent)
        return
    if folder.exists():
        raise RuntimeError(
            "Existing private FFmpeg files differ. Preserve them and provision in a fresh checkout."
        )
    cached = CACHE / f"{FF_BASE}.zip"
    if online:
        CACHE.mkdir(exist_ok=True, parents=True)
        fetch(FF_URL, cached, FF_ZIP, limit=500 * 1024**2)
    if not cached.is_file() or digest(cached) != FF_ZIP:
        raise RuntimeError(
            "Missing the verified FFmpeg archive. Use --download or supply the pinned build."
        )
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as scratch, zipfile.ZipFile(cached) as z:
        staging = Path(scratch) / "ffmpeg"
        (staging / "bin").mkdir(parents=True)
        for member in ("bin/ffmpeg.exe", "bin/ffprobe.exe", "LICENSE", "README.txt"):
            out = staging / member
            with z.open(f"{FF_BASE}/{member}") as src, out.open("xb") as dest:
                shutil.copyfileobj(src, dest, 1 << 20)
            if out.suffix == ".exe" and digest(out) != FF_HASH[out.stem]:
                raise RuntimeError(f"Unexpected SHA-256 for {member}")
        staging.rename(folder)
    print("Provisioned FFmpeg and FFprobe", folder)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--download", action="store_true", help="Allow fetching missing native tools from pinned releases"
    )
    parser.add_argument("--office", action="store_true", help="Include private Office support")
    args = parser.parse_args()
    ensure_ffmpeg(args.download)
    if args.office:
        target = ROOT / "tools" / "LibreOffice"
        if not target.exists():
            from office import extract

            extract(target, args.download)
        verify_office(target, staging=True)
        print("Verified private LibreOffice", target)


if __name__ == "__main__":
    main()
