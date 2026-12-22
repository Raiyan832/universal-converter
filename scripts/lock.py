"""Maintainer utility to produce Windows x64 CPython 3.12 hash locks from pip reports."""

import json
from importlib.metadata import distribution
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def dependencies(names):
    selected = {}

    def visit(name):
        name = canonicalize_name(name)
        if name in selected:
            return
        dist = distribution(name)
        selected[name] = dist.version
        for raw in dist.requires or ():
            requirement = Requirement(raw)
            if not requirement.marker or requirement.marker.evaluate():
                visit(requirement.name)

    for name in names:
        visit(name)
    return dict(sorted(selected.items()))


def lock():
    records = {}
    for path in sorted((ROOT / ".venv").glob("*.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        for item in report.get("install", []):
            name = canonicalize_name(item["metadata"]["name"])
            version = item["metadata"]["version"]
            records[name, version] = item["download_info"]
    names = [n for n in (ROOT / "requirements.in").read_text().splitlines() if n.strip()]
    runtime = dependencies(names)
    dev = dependencies(["pytest", "pytest-qt", "ruff"])
    for file, packages in [("requirements.lock", runtime), ("requirements-dev.lock", dev)]:
        lines = ["# CPython 3.12 / Windows x64. Hardware drivers are not Python dependencies."]
        for name, version in packages.items():
            info = records[name, version]
            assert info["url"].startswith("https://files.pythonhosted.org/") and info["url"].endswith(
                ".whl"
            )
            sha = info["archive_info"]["hashes"]["sha256"]
            lines.append(f"{name}=={version} --hash=sha256:{sha}")
        (ROOT / file).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        print(file, len(packages))


if __name__ == "__main__":
    lock()
