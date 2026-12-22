"""Bounded CLI integration. No input is interpolated into a shell."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from .domain import Problem

HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def env_for_child() -> dict:
    env = dict(os.environ)
    for name in (
        "FFREPORT",
        "AV_LOG_FORCE_COLOR",
        "PYTHONPATH",
        "PYTHONHOME",
        "TESSDATA_PREFIX",
        "PANDOC_DATA_DIR",
        "LUA_PATH",
        "LUA_CPATH",
    ):
        env.pop(name, None)
    env.update(
        HF_HUB_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1",
        TOKENIZERS_PARALLELISM="false",
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
    )
    return env


def describe_error(raw: str) -> Problem:
    msg = raw.strip()[-3000:]
    text = msg.lower()
    if "invalid subsong index" in text:
        return Problem(
            "This song number is unavailable. Enter 0 for all songs or try a lower number.",
            "settings",
            msg,
        )
    if "no space left" in text or "disk full" in text:
        return Problem("Not enough free disk space.", "disk", msg)
    if any(x in text for x in ("encrypted", "password required", "protected by", "drm protected")):
        return Problem(
            "Protected content cannot be converted. Use an authorized, unprotected copy.",
            "protected",
            msg,
        )
    if any(
        x in text
        for x in (
            "unknown encoder",
            "unknown decoder",
            "decoder not found",
            "no decoder",
            "unsupported codec",
            "encoder not found",
        )
    ):
        return Problem(
            "The installed engine lacks a required codec. Try a different output.", "codec", msg
        )
    if "protocol" in text and "whitelist" in text or "not on whitelist" in text:
        return Problem(
            "External or scripted input is disabled. Import a self-contained file.", "protected", msg
        )
    if any(
        detail in text
        for detail in (
            "decode_frame() failed",
            "error submitting packet to decoder",
            "error during decoding",
            "error while decoding stream",
            "corrupt input packet",
            "corrupt decoded frame",
        )
    ):
        return Problem(
            "A media frame could not be decoded. Try an intact input or enable damaged media recovery where available.",
            "corrupt",
            msg,
        )
    if "invalid data found" in text or "moov atom not found" in text:
        return Problem("The file is damaged or its format could not be recognized.", "invalid", msg)
    if "permission denied" in text or "access is denied" in text:
        return Problem("Access denied. Check the input and destination permissions.", "access", msg)
    return Problem(
        (msg.splitlines() or ["The conversion engine stopped unexpectedly."])[-1][:320], "conversion", msg
    )


def run(
    args,
    *,
    cwd: Path | None = None,
    timeout=60,
    max_bytes=4 << 20,
    stdin: bytes | None = None,
    env: dict | None = None,
    check=True,
) -> bytes:
    """Use disk-backed pipes so malformed metadata cannot fill a Python buffer."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            result = subprocess.run(
                [str(arg) for arg in args],
                cwd=cwd,
                env=env or env_for_child(),
                stdin=subprocess.DEVNULL if stdin is None else None,
                input=stdin,
                stdout=out,
                stderr=err,
                creationflags=HIDDEN,
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise Problem(f"Missing engine: {Path(args[0]).name}", "dependency") from exc
        except subprocess.TimeoutExpired as exc:
            raise Problem(f"{Path(args[0]).name} did not respond in time.", "timeout") from exc
        if result.returncode and check:
            err.seek(max(0, err.tell() - 8192))
            raise describe_error(err.read().decode("utf-8", "replace"))
        if out.tell() > max_bytes:
            raise Problem("Engine response exceeded the safety limit.", "limit")
        out.seek(0)
        return out.read()
