"""Export a reviewed Git checkpoint and verify every member against its Git blob."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

if __package__:
    from .source_info import REQUIRED, ROOT
else:
    from source_info import REQUIRED, ROOT

sys.path.insert(0, str(ROOT))

from converter import __version__

FOLDERS = {"converter", "docs", "licenses", "packaging", "scripts", "tests"}
FILES = {
    ".gitattributes",
    ".gitignore",
    ".github/ISSUE_TEMPLATE/bug_report.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "docs/queue.png",
    "pyproject.toml",
    "README.md",
    "THIRD_PARTY.md",
    "requirements.in",
    "requirements.lock",
    "requirements-dev.lock",
}
SUFFIXES = {".py", ".ps1", ".md", ".txt", ".json", ".css", ".svg", ".cs", ".manifest"}
PREFIX = "UniversalConverter-source/"


def git(*args, data=None):
    return subprocess.run(["git", *args], input=data, cwd=ROOT, capture_output=True, check=True).stdout


def validate_name(name):
    path = PurePosixPath(name)
    if (
        not name
        or path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or ":" in name
        or name != path.as_posix()
    ):
        raise ValueError("Invalid source path")
    if name in FILES:
        return
    if (
        path.parts[0] not in FOLDERS
        or path.suffix not in SUFFIXES
        or path.name.lower() == "agents.md"
        or (
            path.suffix == ".json"
            and name
            not in {
                "converter/assets/archive.json",
                "converter/assets/models.json",
                "converter/assets/neural.json",
            }
        )
        or any(part.startswith(".") or part == "__pycache__" for part in path.parts)
    ):
        raise ValueError(f"Review this new source member before packaging: {name}")


def get_tree(revision):
    entries = {}
    for row in git("ls-tree", "-rz", "--full-tree", revision).split(b"\0"):
        if not row:
            continue
        attr, name = row.decode("utf-8").split("\t", 1)
        mode, kind, digest = attr.split()
        if mode not in ("100644", "100755") or kind != "blob":
            raise ValueError(f"Unexpected link or non-file {name}")
        validate_name(name)
        entries[name] = digest
    required = FILES | REQUIRED
    if missing := required - entries.keys():
        raise ValueError("Incomplete checkpoint: " + ", ".join(sorted(missing)))
    return entries


def git_blob(data, digest):
    h = hashlib.new("sha256" if len(digest) == 64 else "sha1", usedforsecurity=False)
    h.update(f"blob {len(data)}\0".encode())
    h.update(data)
    return h.hexdigest()


def verify(file, revision, entries):
    with zipfile.ZipFile(file) as z:
        if z.comment != revision.encode("ascii"):
            raise ValueError("Wrong Git revision in source ZIP")
        if z.namelist() != [PREFIX + name for name in sorted(entries)]:
            raise ValueError("Missing or extra archive members")
        for name, expected in entries.items():
            data = z.read(PREFIX + name)
            if git_blob(data, expected) != expected:
                raise ValueError(f"Source differs from checkpoint: {name}")


def write_zip(file, revision, entries):
    # Timestamp independent of the builder's local time zone. Read repository
    # blobs instead of working tree files to avoid platform line-ending conversion.
    timestamp = int(git("show", "-s", "--format=%ct", revision))
    when = dt.datetime.fromtimestamp(timestamp, dt.UTC).timetuple()[:6]
    names = sorted(entries)
    data = git("cat-file", "--batch", data="".join(entries[n] + "\n" for n in names).encode())
    pos = 0
    with zipfile.ZipFile(file, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.comment = revision.encode("ascii")
        for name in names:
            end = data.index(b"\n", pos)
            digest, kind, size = data[pos:end].decode("ascii").split()
            if digest != entries[name] or kind != "blob":
                raise ValueError("Invalid Git blob metadata")
            pos = end + 1
            member = zipfile.ZipInfo(PREFIX + name, when)
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            body = data[pos : pos + int(size)]
            z.writestr(member, body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            pos += int(size) + 1
    verify(file, revision, entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "dist" / f"UniversalConverter-source-{__version__}.zip"
    )
    target = parser.parse_args().output.resolve()
    sidecar = target.with_suffix(".zip.sha256")
    if target.suffix.lower() != ".zip" or target.exists() or sidecar.exists():
        raise SystemExit("Supply an unused .zip path and checksum path.")
    if git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Review the working tree and checkpoint intended files before exporting HEAD.")
    revision = git("rev-parse", "HEAD").decode().strip()
    entries = get_tree(revision)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        write_zip(staged, revision, entries)
        with staged.open("rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        staged.rename(target)
    with sidecar.open("x", encoding="ascii", newline="\n") as out:
        out.write(f"{sha}  {target.name}\n")
    print(f"Verified {len(entries)} source files at {revision}\n{target}\nSHA-256 {sha}")


if __name__ == "__main__":
    main()
