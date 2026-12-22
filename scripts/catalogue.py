"""Maintainer utility to pin trusted, immutable OCR and Whisper downloads.

Review diffs against the upstream releases before accepting a new catalogue.
This script is not called from the application or from normal builds.
"""

import concurrent.futures
import hashlib
import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "build" / "catalogue"
TARGET = ROOT / "converter" / "assets" / "models.json"


def fingerprint(file):
    with file.open("rb") as f:
        return {"size": file.stat().st_size, "sha256": hashlib.file_digest(f, "sha256").hexdigest()}


def tess(code):
    file = CACHE / f"{code}.traineddata"
    url = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/{commit}/{file.name}"
    if not file.is_file():
        with urllib.request.urlopen(url, timeout=60) as response:
            content = response.read()
            assert len(content) > 50000 and content[0] in range(1, 100)
            file.write_bytes(content)
    return code, dict(url=url, **fingerprint(file))


def whisper(name):
    root = Path.home() / ".cache" / "huggingface" / "hub" / f"models--Systran--faster-whisper-{name}"
    folder = next((root / "snapshots").glob("*"))
    files = {}
    for item in sorted(folder.iterdir()):
        if item.name in (
            "config.json",
            "model.bin",
            "tokenizer.json",
            "vocabulary.txt",
            "vocabulary.json",
            "preprocessor_config.json",
        ):
            url = (
                f"https://huggingface.co/Systran/faster-whisper-{name}/resolve/{folder.name}/{item.name}"
            )
            files[item.name] = dict(url=url, **fingerprint(item))
    assert {"model.bin", "tokenizer.json", "config.json"} <= files.keys()
    return files


if __name__ == "__main__":
    CACHE.mkdir(parents=True, exist_ok=True)
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    commit = json.load(
        urllib.request.urlopen(
            "https://api.github.com/repos/tesseract-ocr/tessdata_fast/commits/main", timeout=30
        )
    )["sha"]
    print(commit, flush=True)
    languages = "eng osd spa deu fra ita por rus jpn kor chi_sim chi_tra hin ara ben ukr urd heb tur vie ell pol nld swe dan fin nor tha tam ind fas ces hun ron bul slk kat mar guj tel mal kan pan nep cat lat".split()
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        ocr = dict(pool.map(tess, languages))
    models = {name: whisper(name) for name in ("tiny", "base", "small", "medium", "large-v3")}
    TARGET.write_text(json.dumps({"ocr": ocr, "whisper": models}, indent=2) + "\n", encoding="utf-8")
    print("Recorded", len(ocr), "OCR files and", len(models), "Whisper models")
