"""Populate a build's model directory, reusing verified local copies when possible."""

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from converter import neural
from converter.resources import BUNDLED, ROOT, install, model_files, model_location, verified_model


def prepare(kind, name, dest, offline=False):
    spec = model_files(kind, name)
    target = dest / kind / name
    source = model_location(kind, name)
    if source:
        verified_model(kind, name)
    elif kind == "ocr" and (ROOT / "build" / "catalogue" / f"{name}.traineddata").exists():
        source = ROOT / "build" / "catalogue"
    elif not offline:
        return install(kind, name, root=dest)
    else:
        raise SystemExit(f"Missing offline source for {kind}/{name}")
    target.mkdir(parents=True, exist_ok=True)
    for file, item in spec.items():
        with (source / file).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != item["sha256"]:
                raise ValueError(f"Incorrect SHA-256 for model file {file}")
        if source.resolve() != target.resolve():
            shutil.copy2(source / file, target / file)
    return target


def prepare_neural(name, dest, offline=False):
    target = dest / "neural" / name
    if neural.locate(name):
        source = neural.locate(name, verify=True)
        if source.resolve() != target.resolve():
            for rel in [*neural.fileset()[name], ".ready"]:
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source / rel, target / rel)
        return target
    cache = ROOT / "build" / "cache"
    if offline and not all((cache / Path(p).name).is_file() for p, _, _ in neural.PACKS[name]):
        raise SystemExit(f"Missing offline source for neural/{name}")
    neural.prepare(name, root=dest, cache=cache)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=BUNDLED)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--ocr", nargs="*", default=["eng", "osd", "spa", "fra", "deu"])
    parser.add_argument("--whisper", nargs="*", default=["base"])
    parser.add_argument("--neural", nargs="*", choices=sorted(neural.PACKS), default=["diarization"])
    args = parser.parse_args()
    for kind in ("ocr", "whisper"):
        for name in getattr(args, kind):
            print(prepare(kind, name, args.output, args.offline))
    for name in args.neural:
        print(prepare_neural(name, args.output, args.offline))
