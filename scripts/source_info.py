"""Check source files and summarize local test results."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "build" / "qa"
RECORDS = RUNS / "summaries"
REQUIRED = {
    "README.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "docs/queue.png",
    "packaging/Standalone.cs",
    "packaging/Standalone.manifest",
    "scripts/standalone.py",
    "THIRD_PARTY.md",
    "converter/__main__.py",
    "docs/USER_GUIDE.md",
    "docs/DEVELOPER.md",
    "docs/FORMATS.md",
    "docs/ENGINEERING_REPORT.md",
    "scripts/build.ps1",
    "scripts/qa.py",
    "scripts/source_info.py",
    "scripts/source_archive.py",
    "pyproject.toml",
    "requirements.in",
    "requirements.lock",
    "requirements-dev.lock",
}
LABEL = re.compile(r"[a-z][a-z0-9-]{0,47}")


def fingerprint():
    paths = [
        ROOT / f
        for f in (
            "requirements.in",
            "requirements.lock",
            "requirements-dev.lock",
            "pyproject.toml",
            "LICENSE",
            "README.md",
            "CONTRIBUTING.md",
            "THIRD_PARTY.md",
            "docs/queue.png",
            "docs/USER_GUIDE.md",
        )
        if (ROOT / f).exists()
    ]
    for folder in ("converter", "packaging", "tests", "scripts"):
        paths.extend(
            p
            for p in (ROOT / folder).rglob("*")
            if p.is_file()
            and "__pycache__" not in p.parts
            and p.suffix in {".py", ".ps1", ".cs", ".json", ".svg", ".css", ".xml", ".manifest"}
        )
    result = hashlib.sha256()
    for path in sorted(paths):
        data = path.read_bytes().replace(b"\r\n", b"\n")
        result.update(path.relative_to(ROOT).as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
    return result.hexdigest()


def git(*args):
    try:
        proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10)
        return proc.stdout.strip() if not proc.returncode else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


# Only these parametrizations use a single public file extension as test ID.
# Never retain arbitrary test arguments, input names or captured console output.
FORMAT_TESTS = {
    "tests.test_media.test_audio_containers": "audio_export",
    "tests.test_trackers.test_tracker_rendering": "tracker_import",
    "tests.test_media.test_video_containers": "video_export",
    "tests.test_media.test_animated_output": "video_animation",
    "tests.test_media.test_frame_sampling": "sampled_frames",
    "tests.test_images.test_available_still_outputs": "still_export",
    "tests.test_stills.test_specialist_roundtrip": "specialist_image_roundtrip",
    "tests.test_images.test_sequence_orders_and_roundtrips": "image_sequence",
    "tests.test_documents.test_available_pandoc_exports": "document_export",
    "tests.test_documents.test_document_roundtrip": "document_roundtrip",
    "tests.test_captions.test_subtitle_roundtrip": "subtitle_roundtrip",
    "tests.test_tables.test_table_roundtrip": "table_roundtrip",
    "tests.test_archives.test_roundtrip_ordinary_files": "archive_roundtrip",
    "tests.test_books.test_legacy_codecs_reconstructed_by_test_reader": "book_export",
    "tests.test_pages.test_pdf_multi_image": "pdf_pages",
    "tests.test_pages.test_ruled_tables": "pdf_table",
}


def record(path, label, stamp, *, started=None, end=None, exit_code=None):
    # Only local pytest JUnit reports. Never store paths, stdout, exception text or private test values.
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid report label")
    suite = ElementTree.parse(path)
    cases = list(suite.iter("testcase"))
    if not cases:
        raise SystemExit("This report has no test cases.")
    counts = dict(passed=0, failure=0, error=0, skipped=0)
    issues = []
    formats = {}
    for case in cases:
        name = case.get("classname", "") + "." + case.get("name", "").split("[")[0]
        status = next((k for k in ("error", "failure", "skipped") if case.find(k) is not None), "passed")
        counts[status] += 1
        if status == "passed" and name in FORMAT_TESTS:
            match = re.search(r"\[([a-z0-9]{2,8}(?:\.[a-z0-9]{1,4})?)\]$", case.get("name", ""))
            if match:
                formats.setdefault(FORMAT_TESTS[name], set()).add(match[1])
        if status != "passed" and re.fullmatch(r"[\w.]+", name):
            issues.append(f"{status} {name}")
    report = {
        "label": label,
        "recorded_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "revision_at_recording": git("rev-parse", "--short", "HEAD"),
        "source_sha256": stamp,
        "junit_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "tested": len(cases),
        "counts": counts,
        "exceptions": sorted(set(issues)),
        "seconds": round(sum(float(s.get("time", "0")) for s in suite.iter("testsuite")), 3),
    }
    if formats:
        report["passed_format_cases"] = {k: sorted(v) for k, v in sorted(formats.items())}
    if started:
        report.update(
            started_utc=started["started_utc"],
            revision_at_start=started["revision_at_start"],
            source_at_end=end,
            source_changed=end != stamp,
            pytest_exit=exit_code,
            python=started["python"],
        )
    RECORDS.mkdir(parents=True, exist_ok=True)
    target = RECORDS / (label + ".json")
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, target)
    return report


def check_source():
    for name in sorted(REQUIRED):
        path = ROOT / name
        if not path.is_file() or not path.stat().st_size:
            raise SystemExit(f"Missing or empty source file: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junit", type=Path, help="Record a just-completed local pytest report")
    parser.add_argument("--label", help="Stable short suite name, e.g. release")
    parser.add_argument("--history", action="store_true", help="Also list every historical test group")
    args = parser.parse_args()
    check_source()
    stamp = fingerprint()
    if args.junit:
        if not LABEL.fullmatch(args.label or ""):
            parser.error("Use --label with a lowercase suite name.")
        record(args.junit, args.label, stamp)
    print("Required source files present.")
    print(
        "Revision", git("rev-parse", "--short", "HEAD") or "unknown", "  Source fingerprint", stamp[:16]
    )
    print("Working tree entries changed:", len(git("status", "--short").splitlines()))
    older = 0
    for file in sorted(RECORDS.glob("*.json")):
        run = json.loads(file.read_text(encoding="utf-8"))
        status = "same source" if run["source_sha256"] == stamp else "historical"
        if (
            status == "historical"
            and not args.history
            and file.stem != "full"
            and not run.get("source_changed")
            and run.get("pytest_exit") in (None, 0)
            and not run["counts"]["failure"]
            and not run["counts"]["error"]
        ):
            older += 1
            continue
        if run.get("source_changed"):
            status = "changed during run"
        if run.get("pytest_exit") not in (None, 0):
            status += " (pytest exit " + str(run["pytest_exit"]) + ")"
        print(file.stem, status, run["counts"], str(run["seconds"]) + " s")
    if older:
        print(f"{older} other historical reports. Use --history to list them.")
    if not RECORDS.exists():
        print("No local test runs recorded.")
    for file in sorted(RUNS.glob("*.pending.json")):
        run_id = file.name.removesuffix(".pending.json")
        if (RUNS / (run_id + ".xml")).exists():
            print("Unrecorded JUnit XML. Once finished, use python scripts/qa.py --recover", run_id)
        else:
            print("In progress or interrupted before JUnit output:", run_id)
    print(
        "Local-only directories present:",
        ", ".join(
            d for d in (".venv", "tools/LibreOffice", "models", "build", "dist") if (ROOT / d).is_dir()
        ),
    )


if __name__ == "__main__":
    main()
