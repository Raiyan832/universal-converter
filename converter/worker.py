"""One worker serves exactly one request and exits, releasing native resources."""

from __future__ import annotations

import json
import os
import sys
import time
import traceback
import zipfile
from dataclasses import asdict, replace
from pathlib import Path

from .domain import Context, Info, Problem, Request, phase
from .registry import adapter_for, combined_routes, match, settings


def send(**message):
    data = json.dumps(message, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    sys.stdout.buffer.write(data.encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def convert(request: Request, tools, work, report):
    from .detect import raw_input
    from .verify import verify

    files = request.files
    if not files:
        raise Problem("Select at least one input.", "invalid")
    for i, info in enumerate(files):
        info.check()
        # Reconstruct raw input flags from the validated numeric description.
        if "raw_args" in info.details:
            files[i] = raw_input(info.path, tools, info.details["raw_spec"])
    first = files[0]
    if len(files) == 1:
        route = match(first, request.route, tools)
    else:
        route = next((r for r in combined_routes(files, tools) if r.key == request.route), None)
        if not route:
            raise Problem("These inputs cannot be combined by this operation.", "direction")
    opts = settings(first, route, tools, request.options)
    os.environ["OMP_NUM_THREADS"] = str(opts["threads"])
    output = work / ("result." + route.suffix)
    c = Context(files, route, opts, tools, work, output, phase(report, 0.015, 0.91))
    report(0.01, "Starting conversion")
    adapter_for(route).execute(c)
    for info in files:
        info.check()
    report(0.93, "Verifying output")
    verification = verify(replace(c, report=phase(report, 0.93, 0.99)))
    report(0.99, "Finishing")
    return dict(verification=verification, warnings=c.warnings, engine=route.key, extension=route.suffix)


def dispatch(op, payload, work, report):
    tools = payload.get("tools", {})
    if op == "discover":
        from .discovery import discover

        return discover(payload.get("hardware", True))
    if op == "inspect":
        from .detect import detect, raw_input

        raw = payload.get("raw")
        info = (
            raw_input(payload["path"], tools, raw) if raw is not None else detect(payload["path"], tools)
        )
        return asdict(info)
    if op == "preview":
        from .preview import preview

        info = Info(**payload["info"])
        info.check()
        return preview(info, tools)
    if op == "preview-output":
        from .preview import compare_images

        req = Request([Info(**payload["info"])], payload["route"], options=payload["options"])
        return compare_images(req, tools, work, report)
    if op == "listen":
        from .preview import cue_audio

        if os.name != "nt":
            raise Problem("Cue playback requires the Windows app.", "feature")
        import winsound

        wav = cue_audio(
            Info(**payload["info"]),
            tools,
            payload["stream"],
            payload["start"],
            payload["end"],
            payload.get("channel"),
        )
        send(progress=0.5, message="Playing cue")
        winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        return True
    if op == "convert":
        return convert(Request.load(payload["request"]), tools, work, report)
    if op == "install":
        if payload["kind"] == "neural":
            from .neural import prepare

            prepare(payload["name"], report, root=work)
            return payload["name"]
        from .resources import install

        return str(install(payload["kind"], payload["name"], report, root=work))
    if op in {"cues", "transcript"}:
        from .engines.captions import package

        info = Info(**payload["info"])
        info.check()
        doc = package(info)
        return doc if op == "transcript" else doc["segments"]
    raise Problem("Unknown worker operation.", "invalid")


def error_details(exc):
    if isinstance(exc, Problem):
        return {"code": exc.code, "message": str(exc), "detail": exc.detail}
    if isinstance(exc, MemoryError):
        return {
            "code": "limit",
            "message": "Worker memory limit reached. Reduce resolution or batch size.",
        }
    if isinstance(exc, PermissionError):
        return {
            "code": "access",
            "message": "Access denied. Check folder permissions or close the file.",
            "detail": str(exc),
        }
    if isinstance(exc, FileNotFoundError):
        return {"code": "missing", "message": "File or required component not found.", "detail": str(exc)}
    if isinstance(exc, ImportError):
        return {
            "code": "dependency",
            "message": "A conversion component could not load.",
            "detail": str(exc),
        }
    if isinstance(exc, OSError) and exc.errno == 28:
        return {"code": "disk", "message": "There is not enough space for the conversion."}
    if isinstance(exc, (ValueError, UnicodeError, zipfile.BadZipFile, EOFError)) or type(
        exc
    ).__module__.startswith(("yaml", "defusedxml", "xml.", "pypdf", "pyarrow", "lxml", "py7zr")):
        return {
            "code": "invalid",
            "message": "Invalid or unsupported content. " + str(exc)[:220],
            "detail": str(exc)[:1000],
        }
    return {
        "code": "engine",
        "message": f"{type(exc).__name__}: {str(exc)[:250]}",
        "detail": traceback.format_exc(limit=6)[-2600:],
    }


def main():
    last = 0.0

    def report(value, message):
        nonlocal last
        now = time.monotonic()
        if now - last >= 0.09 or value >= 0.98:
            send(progress=round(min(1, max(0, value)), 5), message=message)
            last = now

    try:
        envelope = json.loads(sys.stdin.buffer.readline())
        work = Path(envelope["work"]).resolve()
        os.chdir(work)
        send(ready=True)
        result = dispatch(envelope["op"], envelope["payload"], work, report)
        send(result=result)
    except Exception as exc:
        send(error=error_details(exc))


if __name__ == "__main__":
    main()
