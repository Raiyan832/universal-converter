"""Prepare relocatable checked-hash bytecode for frequently imported package files."""

from __future__ import annotations

import py_compile
import sys
import tempfile
from pathlib import Path

IMAGE_MODULES = {"PIL", "pillow_heif", "defusedxml"}


def inventory(root: Path):
    """Select only the application, standard library and common image readers."""
    app, lib = root / "converter", root / "runtime" / "Lib"
    expected = {}
    actual = set()
    for base in (app, lib):
        if not base.is_dir():
            raise ValueError(f"Missing Python source folder: {base.name}")
        for source in base.rglob("*"):
            if source.suffix == ".pyc":
                actual.add(source)
                continue
            if source.suffix != ".py" or not source.is_file():
                continue
            parts = source.relative_to(base).parts
            if base == lib and parts[0] == "site-packages" and parts[1] not in IMAGE_MODULES:
                continue
            # Keep cache paths independent of the build host's PYTHONPYCACHEPREFIX.
            filename = f"{source.stem}.{sys.implementation.cache_tag}.pyc"
            expected[source.parent / "__pycache__" / filename] = source
    return expected, actual


def _compile(root: Path, source: Path, target: Path):
    py_compile.compile(
        str(source),
        cfile=str(target),
        dfile=source.relative_to(root).as_posix(),
        doraise=True,
        optimize=0,
        invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
    )


def prepare(root: Path) -> int:
    expected, actual = inventory(root)
    if actual:
        raise ValueError("Unexpected Python bytecode in the uncompiled package.")
    for target, source in expected.items():
        _compile(root, source, target)
    return len(expected)


def verify(root: Path) -> dict:
    """Regenerate each cache off to the side. Never load a cache to check its contents."""
    expected, actual = inventory(root)
    if missing := expected.keys() - actual:
        raise ValueError(f"Missing bytecode: {min(missing).relative_to(root)}")
    if extra := actual - expected.keys():
        raise ValueError(f"Unexpected bytecode: {min(extra).relative_to(root)}")
    size = 0
    with tempfile.TemporaryDirectory(prefix="uc-check-cache-") as folder:
        candidate = Path(folder) / "expected.pyc"
        for target, source in expected.items():
            _compile(root, source, candidate)
            data = target.read_bytes()
            if candidate.read_bytes() != data:
                raise ValueError(
                    f"Bytecode differs from source: {source.relative_to(root)}. "
                    "Use the same Python build as the packager."
                )
            size += len(data)
    return {"files": len(expected), "bytes": size}
