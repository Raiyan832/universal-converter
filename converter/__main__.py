"""Desktop entrypoint and scriptable command-line client."""

from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from . import __version__, client
from .domain import Problem, Request
from .registry import combined_routes, fields, match, routes


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str), flush=True)


def setting_value(text, *, layout=False):
    try:
        value = json.loads(text)
        json.dumps(value, allow_nan=False)
    except json.JSONDecodeError:
        if not layout:
            return text
        raise Problem("Supply the raw layout as a valid JSON object.", "settings") from None
    except (ValueError, RecursionError):
        raise Problem("Use finite numbers and simple JSON values for settings.", "settings") from None
    if layout and (not isinstance(value, dict) or not value):
        raise Problem("The raw layout must be a nonempty JSON object.", "settings")
    return value


def arguments():
    parser = argparse.ArgumentParser(prog="uconvert", description="Local conversion and transcription")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    gui = commands.add_parser("gui", help="Open the desktop app")
    gui.add_argument("files", type=Path, nargs="*")
    commands.add_parser("engines", help="Inspect installed engines and test hardware encoders")
    inspect = commands.add_parser("inspect", help="Detect content and list valid routes")
    inspect.add_argument("file", type=Path)
    inspect.add_argument("--route", help="Show options for one operation")
    inspect.add_argument("--raw", help="Explicit headerless file layout as JSON")
    conv = commands.add_parser("convert", help="Convert one or more local files")
    conv.add_argument("files", type=Path, nargs="+")
    conv.add_argument("-t", "--to", required=True, help="Operation:extension, e.g. transcribe:srt")
    conv.add_argument(
        "-o", "--output", type=Path, help="Destination folder (default: Converted beside each input)"
    )
    conv.add_argument("--name", default="", help="Filename without the extension")
    conv.add_argument("--combine", action="store_true", help="Combine files in argument order")
    conv.add_argument("--jobs", type=int, default=1, choices=range(1, 9))
    conv.add_argument("--timeout", type=int, default=0)
    conv.add_argument("--memory", type=int, default=8192, help="Worker memory ceiling in MB on Windows")
    conv.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    conv.add_argument("--raw", help="Explicit headerless file layout as JSON")
    conv.add_argument("--progress", action="store_true")
    models = commands.add_parser(
        "models", help="List local models or explicitly download a verified model"
    )
    models.add_argument("kind", nargs="?", choices=["ocr", "whisper", "neural"])
    models.add_argument("name", nargs="?")
    models.add_argument(
        "--verify", action="store_true", help="Verify a local pack by SHA-256 without downloading"
    )
    return parser.parse_args()


def commandline(args):
    if args.command == "models":
        from . import neural
        from .resources import available_models, catalogue, verified_model

        if args.verify:
            if not args.kind or not args.name:
                raise Problem(
                    "Choose a model to verify, such as models whisper base --verify.", "settings"
                )
            path = (
                neural.locate(args.name, verify=True)
                if args.kind == "neural"
                else verified_model(args.kind, args.name)
            )
            emit({"verified": str(path)})
            return 0
        if args.kind and args.name:
            if args.kind == "neural" and args.name not in neural.PACKS:
                raise Problem("Unknown neural model.", "dependency")
            emit(
                {
                    "installed": client.call(
                        "install", {"kind": args.kind, "name": args.name}, timeout=7200
                    )
                }
            )
        else:
            available = {**catalogue(), "neural": neural.PACKS}
            installed = {**available_models(), "neural": neural.installed()}
            kinds = [args.kind] if args.kind else list(available)
            emit(
                {
                    "installed": {k: installed[k] for k in kinds},
                    "available": {k: list(available[k]) for k in kinds},
                }
            )
        return 0
    raw = setting_value(args.raw, layout=True) if getattr(args, "raw", None) is not None else None
    settings = {}
    if args.command == "convert":
        for option in args.set:
            key, sep, value = option.partition("=")
            if not sep or not key.strip():
                raise Problem("Settings must be supplied as key=value.", "settings")
            settings[key.strip()] = setting_value(value)
        if not 512 <= args.memory <= 131072 or args.timeout < 0:
            raise Problem("Set worker memory to 512–131072 MB and a nonnegative timeout.", "settings")
    tools = client.call("discover", {"hardware": True})
    if args.command == "engines":
        emit(tools)
        return 0
    if args.command == "inspect":
        info = client.inspect(args.file, tools, raw=raw)
        if args.route:
            route = match(info, args.route, tools)
            emit([asdict(f) for f in fields(info, route, tools)])
        else:
            emit({"file": asdict(info), "routes": {r.key: asdict(r) for r in routes(info, tools)}})
        return 0
    event = threading.Event()

    def run(paths):
        try:
            infos = [client.inspect(path, tools, raw=raw, cancel=event) for path in paths]
            if args.combine:
                candidates = combined_routes(infos, tools)
                if args.to not in {r.key for r in candidates}:
                    raise Problem(
                        "Available combinations: " + ", ".join(r.key for r in candidates), "direction"
                    )
                key = args.to
            else:
                key = match(infos[0], args.to, tools).key
            req = Request(
                infos, key, str(args.output.absolute()) if args.output else "", args.name, settings
            )

            def report(p, text):
                if args.progress:
                    print(f"{paths[0].name} {p:.0%}  {text}", file=sys.stderr)

            result = client.convert(
                req, tools, report, event, timeout=args.timeout, memory_mb=args.memory
            )
            return {"inputs": paths, **asdict(result)}
        except (Problem, OSError) as exc:
            return {
                "inputs": paths,
                "error": str(exc),
                "category": getattr(exc, "code", "io"),
                "detail": getattr(exc, "detail", ""),
            }

    with ThreadPoolExecutor(args.jobs) as pool:
        try:
            results = list(pool.map(run, [args.files] if args.combine else [[p] for p in args.files]))
        except KeyboardInterrupt:
            event.set()
            return 130
    emit(results)
    return int(any("error" in item for item in results))


def main():
    args = arguments()
    if args.command in ("gui", None):
        from .ui.app import launch

        return launch(getattr(args, "files", []))
    try:
        return commandline(args)
    except (Problem, OSError) as exc:
        emit(
            {
                "error": str(exc),
                "category": getattr(exc, "code", "io"),
                "detail": getattr(exc, "detail", ""),
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
