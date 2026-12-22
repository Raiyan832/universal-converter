"""Opt-in, hash-pinned neural models. Data only, never extract bundled scripts."""

from __future__ import annotations

import hashlib
import json
import shutil
import ssl
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .domain import Problem, quiet
from .resources import ASSETS, BUNDLED, MANAGED, SecureRedirect, managed_target

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
PACKS = {
    "diarization": [
        (
            "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
            6958444,
            "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
        ),
        (
            "speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
            29596979,
            "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5",
        ),
    ],
    "kokoro": [
        (
            "tts-models/kokoro-multi-lang-v1_0.tar.bz2",
            349886476,
            "60703707bc05ccd48d60e1eb723f38b07d6e474795a0b6a588d7220400e0f7a4",
        ),
    ],
}
TITLES = {"diarization": "Speaker labels", "kokoro": "Kokoro · neural voices"}


def fileset():
    return json.loads((ASSETS / "neural.json").read_text(encoding="utf-8"))


def locate(name, verify=False):
    if name not in PACKS:
        raise Problem("Unknown neural model.", "dependency")
    incomplete = False
    spec = fileset()[name]
    for root in (MANAGED, BUNDLED):
        folder = root / "neural" / name
        if not folder.is_dir():
            continue
        try:
            complete = (folder / ".ready").is_file() and all(
                (folder / rel).stat().st_size == item["size"] for rel, item in spec.items()
            )
        except OSError:
            complete = False
        if not complete:
            incomplete = True
            continue
        if not verify:
            return folder
        for rel, item in spec.items():
            path = folder / rel
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                    raise Problem(f"{name} integrity check failed.", "integrity")
        return folder
    if verify:
        if incomplete:
            raise Problem(f"Incomplete {name} package. Reinstall the model.", "integrity")
        raise Problem(f"Download {TITLES[name]} in Engines & models first.", "dependency")


def installed():
    return {
        key: ("Installed" if p.is_relative_to(MANAGED) else "Included")
        for key in PACKS
        if (p := locate(key))
    }


def unpack(name, source, dest):
    if source.suffix == ".onnx":
        shutil.copyfile(source, dest / "embedding.onnx")
        return
    total = 0
    with tarfile.open(str(source), "r|bz2") as archive:
        for item in archive:
            if not item.isfile():
                continue
            root, sep, rel = item.name.partition("/")
            if not sep or "\\" in rel or ":" in rel or ".." in rel.split("/") or rel.startswith("/"):
                raise Problem("Unexpected model path.", "integrity")
            if rel not in {"LICENSE", "README.md", "tokens.txt", "model.onnx", "voices.bin"} and not (
                name == "kokoro" and (rel.startswith("lexicon-") or rel.endswith(".fst"))
            ):
                continue
            if rel.lower().endswith((".py", ".exe", ".bat", ".cmd", ".ps1", ".dll", ".sh")):
                continue
            out = dest / rel
            total += item.size
            if total > 700 << 20 or not out.resolve().is_relative_to(dest.resolve()):
                raise Problem("Invalid model package.", "integrity")
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as src, out.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)


def prepare(name, report=quiet, root=MANAGED, cache=None, index=False):
    assets = PACKS[name]
    total = sum(item[1] for item in assets)
    folder = root / "neural"
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < total * 3:
        raise Problem("Not enough disk space for the model package.", "disk")
    done = 0
    final = folder / name
    if final.exists():
        raise Problem(
            "Model folder already exists. Remove the previous app-managed copy first.", "dependency"
        )
    with tempfile.TemporaryDirectory(dir=folder, prefix=".install-") as tmp:
        dest = Path(tmp) / name
        dest.mkdir()
        for path, size, digest in assets:
            supplied = Path(cache) / Path(path).name if cache else None
            file = supplied if supplied and supplied.exists() else Path(tmp) / Path(path).name
            if not file.exists():
                opener = urllib.request.build_opener(
                    SecureRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context())
                )
                with opener.open(RELEASE + path, timeout=90) as src, file.open("xb") as out:
                    while block := src.read(1 << 20):
                        out.write(block)
                        if out.tell() > size:
                            raise Problem("Model exceeds declared size.", "integrity")
                        done += len(block)
                        report(
                            0.7 * done / total, f"Downloading {TITLES[name]}  ·  {done * 100 // total}%"
                        )
            with file.open("rb") as f:
                if file.stat().st_size != size or hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise Problem(f"Unverified {name} download. Nothing installed.", "integrity")
            report(0.76, "Unpacking verified model data")
            unpack(name, file, dest)
        metadata = {}
        for path in sorted(dest.rglob("*")):
            if path.is_file():
                with path.open("rb") as f:
                    metadata[path.relative_to(dest).as_posix()] = dict(
                        size=path.stat().st_size, sha256=hashlib.file_digest(f, "sha256").hexdigest()
                    )
        if not index and metadata != fileset()[name]:
            raise Problem("Invalid extracted model contents.", "integrity")
        (dest / ".ready").touch()
        dest.rename(final)
        return metadata


def remove(name):
    if name not in PACKS:
        raise Problem("Unknown model.", "dependency")
    folder = managed_target("neural", name)
    parents = set()
    for rel in [*fileset()[name].keys(), ".ready"]:
        file = folder / rel
        if file.parent.resolve() == folder.resolve() / Path(rel).parent:
            file.unlink(missing_ok=True)
            parents.update(p for p in file.parents if p != folder and p.is_relative_to(folder))
    for path in sorted(parents, reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


# IDs follow the upstream v1.0 voice table. Only list voices for which this
# build includes pronunciation resources, not every embedding in voices.bin.
VOICE_NAMES = {
    0: "Alloy",
    1: "Aoede",
    2: "Bella",
    3: "Heart",
    4: "Jessica",
    5: "Kore",
    6: "Nicole",
    7: "Nova",
    8: "River",
    9: "Sarah",
    10: "Sky",
    11: "Adam",
    12: "Echo",
    13: "Eric",
    14: "Fenrir",
    15: "Liam",
    16: "Michael",
    17: "Onyx",
    18: "Puck",
    19: "Santa",
    20: "Alice",
    21: "Emma",
    22: "Isabella",
    23: "Lily",
    24: "Daniel",
    25: "Fable",
    26: "George",
    27: "Lewis",
    45: "Xiaobei",
    46: "Xiaoni",
    47: "Xiaoxiao",
    48: "Xiaoyi",
    49: "Yunjian",
    50: "Yunxi",
    51: "Yunxia",
    52: "Yunyang",
}


def voices():
    return [
        {
            "id": f"kokoro-{i}",
            "name": "Kokoro " + name,
            "language": "zh-CN" if i >= 45 else "en-GB" if i >= 20 else "en-US",
        }
        for i, name in VOICE_NAMES.items()
    ]


def speak(c, text, file, video):
    import wave

    import numpy as np
    import sherpa_onnx as so

    from .engines.speech import Passage, render_card, speech_chunks

    folder = locate("kokoro", True)
    sid = int(c.settings["voice"].split("-")[1])
    english = "gb" if 20 <= sid < 28 else "us"
    lex = [folder / f"lexicon-{english}-en.txt", folder / "lexicon-zh.txt"]
    config = so.OfflineTtsKokoroModelConfig(
        model=str(folder / "model.onnx"),
        voices=str(folder / "voices.bin"),
        tokens=str(folder / "tokens.txt"),
        lexicon=",".join(map(str, lex)),
    )
    cfg = so.OfflineTtsConfig(model=so.OfflineTtsModelConfig(kokoro=config, num_threads=c.threads))
    if not cfg.validate():
        raise Problem("Invalid Kokoro voice package.", "dependency")
    tts = so.OfflineTts(cfg)
    rate, total, position = tts.sample_rate, 0, 0
    sequence = []
    c.warn("Kokoro uses a local pronunciation dictionary. Check uncommon words, numbers and names.")
    with wave.open(str(file), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for n, (raw, phrase, pause) in enumerate(
            speech_chunks(text, 160 if video else 250, c.settings["pronounce"])
        ):
            generated = tts.generate(phrase, sid=sid, speed=c.settings["rate"])
            signal = np.asarray(generated.samples)
            if not len(signal) or not np.isfinite(signal).all():
                raise Problem(
                    "Unable to pronounce a passage. Try a Windows voice or add a pronunciation rule.",
                    "feature",
                )
            pause_frames = round(rate * c.settings["pause"] / 1000) if pause else 0
            size = len(signal) + pause_frames
            if (total + size) * 2 >= (1 << 32) - 64:
                raise Problem("Narration exceeds WAV capacity. Split it by chapter.", "limit")
            out.writeframesraw((np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes())
            out.writeframesraw(b"\0" * (pause_frames * 2))
            total += size
            if video:
                render_card(raw, c.work / f"card{n:06d}.png", n + 1, c.settings["slide_theme"])
            if video or c.target == "m4b":
                sequence.append(Passage(raw, (total - size) / rate, total / rate, pause))
            position += len(raw)
            c.report(0.1 + 0.67 * position / len(text), f"Narrating passage {n + 1}")
    c.metrics.update(voice="Kokoro " + VOICE_NAMES[sid], narration_seconds=round(total / rate, 3))
    return total / rate, sequence


def diarize(c, path, cues):
    """Estimate anonymous speaker labels and align each cue to maximum temporal overlap."""
    import numpy as np
    import sherpa_onnx as so

    if path.stat().st_size > 16000 * 2 * 7200:
        raise Problem(
            "Two hours is the memory limit for speaker clustering. Select a shorter range or turn off speaker labels.",
            "limit",
        )
    folder = locate("diarization", True)
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(folder / "model.onnx")),
            num_threads=c.threads,
        ),
        embedding=so.SpeakerEmbeddingExtractorConfig(
            model=str(folder / "embedding.onnx"), num_threads=c.threads
        ),
        clustering=so.FastClusteringConfig(num_clusters=c.settings["speakers"] or -1, threshold=0.5),
    )
    if not cfg.validate():
        raise Problem("Invalid speaker model package.", "dependency")
    engine = so.OfflineSpeakerDiarization(cfg)
    if engine.sample_rate != 16000:
        raise Problem("Speaker segmentation requires a 16 kHz model.", "dependency")
    samples = np.fromfile(path, dtype="<i2").astype("float32")
    samples /= 32768
    if len(samples) < 16000:
        raise Problem("Speaker labels require at least one second of audio.", "settings")

    def progress(n, total):
        c.report(0.82 + 0.14 * n / max(1, total), "Clustering speakers")
        return 0

    spans = engine.process(samples, callback=progress).sort_by_start_time()
    c.metrics["speakers"] = label_speakers(cues, spans, c.settings.get("speaker_words", False))
    c.warn("Speaker labels are estimates. Overlapping speech and short turns can be misassigned.")


def label_speakers(cues, spans, use_words):
    names, pos = {}, 0

    def identify(item, candidates, fallback):
        overlaps = {}
        for part in candidates:
            duration = min(item["end"], part.end) - max(item["start"], part.start)
            if duration > 0:
                overlaps[part.speaker] = overlaps.get(part.speaker, 0) + duration
        if not overlaps:
            return fallback
        best = max(overlaps, key=overlaps.get)
        return names.setdefault(best, f"Speaker {len(names) + 1}")

    for cue in cues:
        while pos < len(spans) and spans[pos].end <= cue["start"]:
            pos += 1
        k = pos
        while k < len(spans) and spans[k].start < cue["end"]:
            k += 1
        options = spans[pos:k]
        cue["speaker"] = identify(cue, options, "Unassigned")
        if use_words:
            for word in cue.get("words", []):
                word["speaker"] = identify(word, options, cue["speaker"])
    return len(names)
