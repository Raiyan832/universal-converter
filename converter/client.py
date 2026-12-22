"""The only API the GUI and CLI need. Stage, run, validate and atomically publish."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

from .domain import Cancelled, Info, Problem, Request, Result, quiet
from .isolation import ProcessTree
from .process import HIDDEN, env_for_child
from .resources import ROOT
from .safety import output_dir, output_stem, publish


def python_binary():
    binary = Path(sys.executable)
    if binary.name.lower() == "pythonw.exe":
        return str(binary.with_name("python.exe"))
    return str(binary)


def _communicate(proc, body, messages):
    # A stalled native loader can block even the initial write of a large
    # request. Keep cancellation and startup deadlines on the monitor thread.
    try:
        with proc.stdin:
            proc.stdin.write(body)
        for line in proc.stdout:
            if line.startswith(b"{"):
                try:
                    messages.put(json.loads(line))
                except (ValueError, UnicodeError):
                    continue
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        messages.put(None)


def _call(op, payload, work, report, cancel, timeout, memory_mb):
    if cancel and cancel.is_set():
        raise Cancelled()
    try:
        body = (
            json.dumps(dict(op=op, payload=payload, work=str(work)), allow_nan=False).encode("ascii")
            + b"\n"
        )
    except (ValueError, TypeError, RecursionError):
        raise Problem(
            "The request contains invalid settings. Use finite numbers and plain text.", "settings"
        ) from None
    env = env_for_child()
    env.update(TEMP=str(work), TMP=str(work), TMPDIR=str(work))
    started = time.monotonic()
    messages = queue.Queue()
    with (
        tempfile.TemporaryFile() as stderr,
        subprocess.Popen(
            [python_binary(), "-B", "-s", "-X", "utf8", "-m", "converter.worker"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            creationflags=HIDDEN,
            start_new_session=os.name != "nt",
        ) as proc,
    ):
        tree = None
        try:
            tree = ProcessTree(proc, memory_mb)
            reader = threading.Thread(target=_communicate, args=(proc, body, messages), daemon=True)
            reader.start()
            monitor = 0
            finished = None
            ready = False
            while True:
                if cancel and cancel.is_set():
                    raise Cancelled()
                now = time.monotonic()
                if not ready and now - started > 45:
                    raise Problem(
                        "The worker did not start. Check application files and temporary storage.",
                        "timeout",
                    )
                if timeout and now - started > timeout:
                    raise Problem(
                        "Worker timed out. Try a smaller selection or increase the time limit.", "timeout"
                    )
                if op in {"convert", "preview-output"} and now - monitor > 1:
                    monitor = now
                    if shutil.disk_usage(work).free < 16 << 20:
                        raise Problem(
                            "Destination disk is almost full. Stopped to preserve free space.", "disk"
                        )
                try:
                    event = messages.get(timeout=0.08)
                except queue.Empty:
                    continue
                if event is None:
                    break
                if "ready" in event:
                    ready = True
                elif "progress" in event:
                    report(event["progress"], event["message"])
                else:
                    finished = event
            code = proc.wait(timeout=10)
            reader.join(timeout=1)
            if code != 0 or not finished:
                stderr.seek(max(0, stderr.tell() - 1400))
                detail = stderr.read().decode("utf-8", "replace")
                category = (
                    "gpu-worker" if op == "convert" and (work / "cuda.pending").is_file() else "worker"
                )
                raise Problem(
                    f"Worker stopped unexpectedly (exit {code}). Check memory, drivers and the selected engine.",
                    category,
                    detail,
                )
            if "error" in finished:
                raise Problem(**finished["error"])
            return finished["result"]
        finally:
            if tree:
                if proc.poll() is None:
                    tree.stop()
                tree.close()
            elif proc.poll() is None:
                proc.kill()


def call(op, payload, report=quiet, cancel=None, timeout=120, memory_mb=4096):
    if op == "install":
        from .resources import managed_target

        target = managed_target(payload["kind"], payload["name"])
        if target.exists():
            raise Problem(
                "This model folder already exists. Remove the app-installed copy before reinstalling.",
                "dependency",
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        # The client, not the disposable worker, owns the scratch directory.
        # Cancellation kills the process tree, then the context manager cleans up.
        with tempfile.TemporaryDirectory(prefix=".install-", dir=target.parent) as folder:
            work = Path(folder)
            _call(op, payload, work, report, cancel, timeout, memory_mb)
            if cancel and cancel.is_set():
                raise Cancelled()
            staged = work / payload["kind"] / payload["name"]
            if (
                not staged.is_dir()
                or staged.resolve() != work.resolve() / payload["kind"] / payload["name"]
            ):
                raise Problem("Missing verified model files.", "integrity")
            if target.exists():
                raise Problem("The model was installed by another job.", "dependency")
            staged.rename(target)
            return str(target)
    with tempfile.TemporaryDirectory(prefix="uconvert-") as folder:
        return _call(op, payload, Path(folder), report, cancel, timeout, memory_mb)


def inspect(path, tools, raw=None, cancel=None) -> Info:
    return Info(
        **call("inspect", {"path": str(Path(path).absolute()), "tools": tools, "raw": raw}, cancel=cancel)
    )


def preview(info, tools, cancel=None):
    return call("preview", {"info": asdict(info), "tools": tools}, cancel=cancel, timeout=30)


def preview_output(info, route, options, tools, *, cancel=None, timeout=120, memory_mb=4096):
    return call(
        "preview-output",
        {"info": asdict(info), "route": route, "options": options, "tools": tools},
        cancel=cancel,
        timeout=timeout,
        memory_mb=memory_mb,
    )


def _publish_result(temp, dest, stem, ext, cancel):
    if temp.stat().st_dev == dest.stat().st_dev:
        return publish(temp, dest, stem, ext)
    # A deep destination can force staging on a different volume. Keep
    # publication atomic there too, verifying the transfer before rename.
    with tempfile.TemporaryDirectory(dir=dest, prefix=".uconvert-") as directory:
        copy = Path(directory) / temp.name
        digest = hashlib.sha256()
        with temp.open("rb") as src, copy.open("xb") as target:
            while chunk := src.read(1 << 20):
                if cancel and cancel.is_set():
                    raise Cancelled()
                digest.update(chunk)
                target.write(chunk)
        with copy.open("rb") as check:
            if hashlib.file_digest(check, "sha256").digest() != digest.digest():
                raise Problem("The cross-drive copy could not be verified.", "verification")
        if cancel and cancel.is_set():
            raise Cancelled()
        return publish(copy, dest, stem, ext)


def staging_parent(dest: Path, office: bool) -> Path:
    # Native Windows loaders and long LibreOffice profile paths need headroom.
    # Some LibreOffice releases also reinterpret literal '%' as URL escapes,
    # even when --outdir is a file URI. Avoid exposing those paths to Office.
    if os.name != "nt":
        return dest
    limit = 120 if office else 200

    def compatible(path):
        return len(str(path).encode("utf-16-le")) <= 2 * limit and (not office or "%" not in str(path))

    if compatible(dest):
        return dest
    candidates = [Path(tempfile.gettempdir())]
    if appdata := os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(appdata) / "Temp")
    locations = [dest]
    for candidate in candidates:
        if not candidate.is_absolute() or not candidate.is_dir():
            continue
        if compatible(candidate):
            return candidate
        locations.append(candidate)
    if office:
        locations = [path for path in locations if "%" not in str(path)]
    if not locations:
        raise Problem(
            "LibreOffice needs a short temporary folder without a percent sign. "
            "Choose a different output directory.",
            "path",
        )
    return min(locations, key=lambda p: len(str(p).encode("utf-16-le")))


def convert(
    request: Request, tools: dict, report=quiet, cancel=None, timeout=0, memory_mb=8192
) -> Result:
    started = time.perf_counter()
    try:
        return _convert(request, tools, report, cancel, timeout, memory_mb)
    except Problem as exc:
        if (
            exc.code != "gpu-worker"
            or request.route.split(":")[0] not in {"transcribe", "lecture"}
            or request.options.get("device", "auto") != "auto"
        ):
            raise
    # Some native CUDA failures terminate the process without a Python exception.
    # Retry once on CPU in a fresh workspace, respecting the original deadline.
    if cancel and cancel.is_set():
        raise Cancelled()
    remaining = timeout - (time.perf_counter() - started) if timeout else 0
    if timeout and remaining <= 0:
        raise Problem("No time left for CPU fallback. Increase the time limit or select CPU.", "timeout")
    retry = replace(request, options={**request.options, "device": "cpu"})
    report(0, "The GPU worker stopped. Retrying on CPU")
    result = _convert(retry, tools, report, cancel, remaining, memory_mb)
    result.seconds = time.perf_counter() - started
    result.warnings.append("The GPU worker stopped unexpectedly. A fresh CPU worker completed the job.")
    return result


def _convert(request, tools, report, cancel, timeout, memory_mb) -> Result:
    if not request.files:
        raise Problem("No input files.", "invalid")
    info = request.files[0]
    started = time.monotonic()
    dest = output_dir(request.directory, info.file)
    stem = output_stem(request.stem, info.file.stem + (" combined" if len(request.files) > 1 else ""))
    from .engines.documents import bridge_target
    from .engines.tables import OFFICE_SHEETS

    office = request.route.startswith("office") or any(
        bridge_target(item) or item.fmt in OFFICE_SHEETS for item in request.files
    )
    staging = staging_parent(dest, office)
    with tempfile.TemporaryDirectory(dir=staging, prefix=".uconvert-") as folder:
        work = Path(folder)
        if os.name == "nt" and len(str(work).encode("utf-16-le")) >= 508:
            raise Problem("Choose a shorter output path or Windows temporary folder.", "path")
        result = _call(
            "convert",
            {"tools": tools, "request": request.dump()},
            work,
            report,
            cancel,
            timeout,
            memory_mb,
        )
        if cancel and cancel.is_set():
            raise Cancelled()
        ext = result.pop("extension")
        temp = work / ("result." + ext)
        if temp.is_symlink() or not temp.is_file():
            raise Problem("Missing staged output.", "verification")
        size = temp.stat().st_size
        path = _publish_result(temp, dest, stem, ext, cancel)
    report(1, "Complete")
    return Result(str(path), size, time.monotonic() - started, **result)
