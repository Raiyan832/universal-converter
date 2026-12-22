"""Maintainer-only downloads to build/cache. Does not execute any downloaded programs."""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

CACHE = Path(__file__).resolve().parents[1] / "build" / "cache"
OFFICE_URL = "https://download.documentfoundation.org/libreoffice/stable/26.8.3/win/x86_64/LibreOffice_26.8.3_Win_x86-64.msi"
OFFICE_HASH = "0e6918c273eabbdbbd800ee0dacbbf130a14c13c2e4cec861b06dd59e015bf94"
LICENSES = {
    "LGPL-3.0": "https://raw.githubusercontent.com/qt/qtbase/dev/LICENSES/LGPL-3.0-only.txt",
    "GPL-3.0": "https://raw.githubusercontent.com/qt/qtbase/dev/LICENSES/GPL-3.0-only.txt",
    "GPL-2.0": "https://raw.githubusercontent.com/qt/qtbase/dev/LICENSES/GPL-2.0-only.txt",
    "Whisper": "https://raw.githubusercontent.com/openai/whisper/main/LICENSE",
    "CTranslate2": "https://raw.githubusercontent.com/OpenNMT/CTranslate2/master/LICENSE",
    "tessdata_fast": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/87416418657359cb625c412a48b6e1d6d41c29bd/LICENSE",
    "sherpa-onnx": "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/master/LICENSE",
    "3D-Speaker": "https://raw.githubusercontent.com/modelscope/3D-Speaker/main/LICENSE",
    "Silero-VAD": "https://raw.githubusercontent.com/snakers4/silero-vad/master/LICENSE",
}
ASSETS = {
    "speaker-segmentation-models": "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "speaker-recongition-models": "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "tts-models": "kokoro-multi-lang-v1_0.tar.bz2",
}


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url, dst, sha256="", limit=1024**3):
    if dst.is_file() and (not sha256 or digest(dst) == sha256):
        print("Cached", dst.name, flush=True)
        return
    temp = dst.with_suffix(dst.suffix + ".tmp")
    h = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(url, timeout=120) as response, temp.open("wb") as out:
        if not response.geturl().startswith("https://"):
            raise ValueError("HTTPS required")
        while block := response.read(1 << 20):
            size += len(block)
            if size > limit:
                raise ValueError("Too large")
            h.update(block)
            out.write(block)
    if sha256 and h.hexdigest() != sha256:
        raise ValueError(f"{dst.name} SHA-256 mismatch")
    temp.replace(dst)
    print(dst.name, size, h.hexdigest(), flush=True)


def download_office():
    CACHE.mkdir(parents=True, exist_ok=True)
    path = OFFICE_URL.split("/libreoffice/stable/")[1]
    for url in (
        OFFICE_URL,
        "https://mirrors.ocf.berkeley.edu/tdf/libreoffice/stable/" + path,
        "https://downloadarchive.documentfoundation.org/libreoffice/old/"
        + path.replace("26.8.3/", "26.8.3.1/"),
        "https://mirror.us.leaseweb.net/tdf/libreoffice/stable/" + path,
        "https://ftp.osuosl.org/pub/tdf/libreoffice/stable/" + path,
        "https://mirror.csclub.uwaterloo.ca/tdf/libreoffice/stable/" + path,
    ):
        try:
            fetch(url, CACHE / "LibreOffice.msi", OFFICE_HASH)
            return
        except (OSError, ValueError) as error:
            print("Office", url, str(error), flush=True)
    raise RuntimeError("No mirror supplied the pinned LibreOffice MSI")


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    selected = sys.argv[1:] or ["licences", "office", "audio"]
    if "licences" in selected:
        for title, url in LICENSES.items():
            try:
                fetch(url, CACHE / (title + ".txt"), limit=256 * 1024)
            except Exception as e:
                print(title, str(e), flush=True)
    if "office" in selected:
        download_office()
    if "audio" in selected:
        for tag, name in ASSETS.items():
            try:
                url = "https://api.github.com/repos/k2-fsa/sherpa-onnx/releases/tags/" + tag
                with urllib.request.urlopen(url, timeout=40) as response:
                    obj = json.load(response)
                entry = next(e for e in obj["assets"] if e["name"] == name)
                digest = (entry.get("digest") or "").removeprefix("sha256:")
                fetch(entry["browser_download_url"], CACHE / name, digest, entry["size"])
            except Exception as e:
                print(tag, type(e).__name__, str(e), flush=True)


if __name__ == "__main__":
    main()
