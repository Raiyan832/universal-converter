"""Run the real pytest suite and bind its private JUnit XML to a public aggregate.

    python scripts/qa.py --label full
    python scripts/qa.py --label office -- tests/test_office.py
    python scripts/qa.py --recover RUN_ID

Do not include user paths, command lines, captured logs or test parameters in
the source tree. The start record and raw XML are local to build/qa.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime
from uuid import uuid4
from xml.etree.ElementTree import ParseError

if __package__:
    from . import source_info
else:
    import source_info


def begin(label):
    if not source_info.LABEL.fullmatch(label):
        raise ValueError("Select a lowercase suite label, e.g. office.")
    now = datetime.now(UTC)
    run_id = f"{label}-{now:%Y%m%dT%H%M%S}-{uuid4().hex[:8]}"
    run = dict(
        label=label,
        started_utc=now.isoformat(timespec="seconds"),
        revision_at_start=source_info.git("rev-parse", "--short", "HEAD"),
        source_sha256=source_info.fingerprint(),
        python=platform.python_version(),
    )
    source_info.RUNS.mkdir(exist_ok=True, parents=True)
    path = source_info.RUNS / f"{run_id}.pending.json"
    with path.open("x", encoding="utf-8") as out:
        json.dump(run, out, indent=2)
    return run_id


def finish(run_id, exit_code=None):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}-\d{8}T\d{6}-[a-f0-9]{8}", run_id):
        raise ValueError("Use the run ID shown by scripts/source_info.py.")
    pending = source_info.RUNS / f"{run_id}.pending.json"
    run = json.loads(pending.read_text(encoding="utf-8"))
    report = source_info.record(
        source_info.RUNS / f"{run_id}.xml",
        run["label"],
        run["source_sha256"],
        started=run,
        end=source_info.fingerprint(),
        exit_code=exit_code,
    )
    os.replace(pending, source_info.RUNS / f"{run_id}.done.json")
    print("Recorded", run["label"], report["counts"], report["seconds"], "seconds.")
    if report["source_changed"]:
        print("Source changed during the run. Repeat against a stable checkout before release.")
    if exit_code is None:
        print("Recovered XML. The original process exit code is unknown.")
    return report


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--label", default="full")
    group.add_argument("--recover", help="Record completed XML after an interruption")
    parser.add_argument("--no-skips", action="store_true", help="Require all tests to run")
    parser.add_argument("tests", nargs=argparse.REMAINDER, help="Additional pytest arguments after --")
    args = parser.parse_args()
    source_info.check_source()
    exit_code = None
    try:
        if args.recover:
            report = finish(args.recover)
        else:
            tests = args.tests[1:] if args.tests[:1] == ["--"] else args.tests
            if any(opt.startswith(("--junit-xml", "--junitxml")) for opt in tests):
                parser.error("The runner manages its own JUnit file.")
            run_id = begin(args.label)
            print("Starting", run_id, flush=True)
            env = {**os.environ, "UCONVERT_HOME": str(source_info.RUNS / (run_id + "-profile"))}
            cmd = [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "pytest",
                "-q",
                "-ra",
                "--tb=short",
                "--junitxml=" + str(source_info.RUNS / (run_id + ".xml")),
                *tests,
            ]
            exit_code = subprocess.run(cmd, cwd=source_info.ROOT, env=env).returncode
            report = finish(run_id, exit_code)
    except (OSError, ValueError, KeyError, ParseError) as exc:
        parser.exit(2, f"Unable to complete the test record. {exc}\n")
    counts = report["counts"]
    return exit_code or int(
        bool(
            counts["failure"]
            or counts["error"]
            or report["source_changed"]
            or args.no_skips
            and counts["skipped"]
        )
    )


if __name__ == "__main__":
    sys.exit(main())
