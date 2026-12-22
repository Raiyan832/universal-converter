"""Explicit online check of pinned public model downloads. No user files are read."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--speech", action="store_true", help="Also fetch the tiny Whisper and speaker models"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="universal-model-check-") as scratch:
        os.environ["UCONVERT_HOME"] = scratch
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from converter import client, neural, resources
        from converter.domain import Cancelled, Problem

        assert resources.MANAGED.parent == Path(scratch)
        cancel = threading.Event()
        try:
            client.call(
                "install", {"kind": "ocr", "name": "eng"}, lambda *_: cancel.set(), cancel, timeout=120
            )
        except Cancelled:
            assert not any(resources.MANAGED.rglob("*.traineddata"))
            assert not list(resources.MANAGED.rglob(".install-*"))
            print("Cancellation left no model or installation staging", flush=True)
        else:
            raise AssertionError("The cancellation callback did not run")
        checks = [("ocr", "eng")]
        if args.speech:
            checks += [("neural", "diarization"), ("whisper", "tiny")]
        errors = []
        for kind, name in checks:
            try:
                target = Path(client.call("install", {"kind": kind, "name": name}, timeout=480))
                assert target == resources.MANAGED / kind / name
                verified = (
                    neural.locate(name, True)
                    if kind == "neural"
                    else resources.verified_model(kind, name)
                )
                assert target == verified
                print("Download, verification and managed selection passed", kind, name, flush=True)
                if kind == "neural":
                    neural.remove(name)
                else:
                    resources.uninstall(kind, name)
                assert not target.exists()
                print("Uninstall passed", name, flush=True)
            except (Problem, OSError) as exc:
                errors.append((kind, name, str(exc)[:200]))
        if errors:
            raise SystemExit(errors)


if __name__ == "__main__":
    main()
