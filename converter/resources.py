"""Local engine, model and resource locations. Networks are opt-in, only in install()."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import sys
import tempfile
import urllib.request
from functools import lru_cache
from pathlib import Path

from .domain import Problem, Progress, quiet

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "converter" / "assets"
DATA = Path(
    os.environ.get("UCONVERT_HOME")
    or Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "UniversalConverter"
)
BUNDLED = ROOT / "models"
MANAGED = DATA / "models"


def cache_root() -> Path:
    return Path(
        os.environ.get("HF_HUB_CACHE")
        or Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
    )


@lru_cache
def catalogue() -> dict:
    return json.loads((ASSETS / "models.json").read_text(encoding="utf-8"))


def model_files(kind: str, name: str) -> dict:
    try:
        items = catalogue()[kind][name]
    except KeyError:
        raise Problem(
            "Unknown model. Refresh Engines and select an available model.", "dependency"
        ) from None
    return {name + ".traineddata": items} if kind == "ocr" else items


def managed_target(kind: str, name: str) -> Path:
    """Only known package names may be placed in app-managed model storage."""
    if kind == "neural":
        from .neural import PACKS

        if name not in PACKS:
            raise Problem("Unknown neural model.", "dependency")
    else:
        model_files(kind, name)
    target = MANAGED / kind / name
    if target.resolve() != MANAGED.resolve() / kind / name:
        raise Problem("Unexpected link in model storage. Check the model directory.", "path")
    return target


def model_location(kind, name) -> Path | None:
    files = model_files(kind, name)
    relative = Path(kind) / name
    candidates = [MANAGED / relative, BUNDLED / relative]
    if kind == "whisper":
        revision = files["model.bin"]["url"].split("/resolve/")[1].split("/")[0]
        candidates.append(
            cache_root() / f"models--Systran--faster-whisper-{name}" / "snapshots" / revision
        )
    for path in candidates:
        try:
            if all((path / f).stat().st_size == rec["size"] for f, rec in files.items()):
                return path
        except OSError:
            continue
    return None


def available_models() -> dict:
    installed = {}
    for kind, models in catalogue().items():
        installed[kind] = {}
        for name in models:
            folder = model_location(kind, name)
            if folder:
                installed[kind][name] = (
                    "Installed"
                    if folder.is_relative_to(MANAGED)
                    else "Included"
                    if folder.is_relative_to(BUNDLED)
                    else "Local cache"
                )
    return installed


def verified_model(kind: str, name: str) -> Path:
    folder = model_location(kind, name)
    if not folder:
        raise Problem(f"Install {name} in Engines → Models first.", "dependency")
    for file, item in model_files(kind, name).items():
        with (folder / file).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                raise Problem(f"The {name} model failed its integrity check. Reinstall it.", "integrity")
    return folder


class SecureRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit

        parsed = urlsplit(newurl)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not (
            host
            in {
                "huggingface.co",
                "raw.githubusercontent.com",
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }
            or host.endswith((".hf.co", ".huggingface.co"))
        ):
            raise Problem("Unexpected model download redirect.", "integrity")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def install(kind: str, name: str, report: Progress = quiet, root: Path = MANAGED) -> Path:
    """Download a public, pinned weight set. Never use credentials or upload user content."""
    files = model_files(kind, name)
    total = sum(x["size"] for x in files.values())
    done = 0
    target = root / kind / name
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < total + 16 * 1024**2:
        raise Problem("Not enough free space for the selected model.", "disk")
    opener = urllib.request.build_opener(
        SecureRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".fetch-") as tmp:
        for file, item in files.items():
            out = Path(tmp) / file
            digest = hashlib.sha256()
            with opener.open(item["url"], timeout=40) as response, out.open("xb") as stream:
                while chunk := response.read(512 * 1024):
                    if stream.tell() + len(chunk) > item["size"]:
                        raise Problem(f"{file} exceeded its expected size.", "integrity")
                    digest.update(chunk)
                    stream.write(chunk)
                    done += len(chunk)
                    report(done / total, f"Downloading {name}  ·  {done * 100 // total}%")
            if digest.hexdigest() != item["sha256"] or out.stat().st_size != item["size"]:
                raise Problem(f"Invalid checksum for {file}. Nothing installed.", "integrity")
        target.mkdir(exist_ok=True)
        for file in files:
            os.replace(Path(tmp) / file, target / file)
    return target


def uninstall(kind: str, name: str) -> None:
    """Only remove files managed by this application, never a shared model cache."""
    files = model_files(kind, name)
    folder = managed_target(kind, name)
    for file in files:
        (folder / file).unlink(missing_ok=True)
    if folder.exists() and not any(folder.iterdir()):
        folder.rmdir()


def executable(name: str) -> str:
    """Only search fixed locations or absolute PATH entries, never an input directory."""
    filename = name + (".exe" if os.name == "nt" else "")
    locations = [ROOT / "tools" / name, ROOT / "tools"]
    if name in {"ffmpeg", "ffprobe"}:
        locations.insert(0, ROOT / "tools" / "ffmpeg" / "bin")
    if name == "pandoc":
        locations.extend(
            [
                ROOT / "runtime" / "Lib" / "site-packages" / "pypandoc" / "files",
                Path(sys.prefix) / "Lib" / "site-packages" / "pypandoc" / "files",
            ]
        )
    if name == "soffice":
        locations.extend(
            [
                ROOT / "tools" / "LibreOffice" / "program",
                Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "LibreOffice" / "program",
            ]
        )
    locations.extend(Path(entry.strip('"')) for entry in os.get_exec_path() if entry)
    for directory in locations:
        path = directory / filename
        if directory.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    return ""
