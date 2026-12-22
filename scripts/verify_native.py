"""Check normal import dependencies of trusted application images in a Windows build.

This is a packaging check. It covers named imports seen in x64 images and the
VC14 runtime exports. System32 availability reflects the verification host.
Runtime-loaded plugins, GPU drivers and delay-loaded symbols need live tests.
"""

from __future__ import annotations

import os
from collections import defaultdict
from pathlib import Path

import pefile

AMD64 = 0x8664
VC_LIBS = (
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "msvcp140_codecvt_ids.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
    "concrt140.dll",
    "vcomp140.dll",
)
DIRECTORY = pefile.DIRECTORY_ENTRY


def exports(path):
    with pefile.PE(str(path), fast_load=True) as pe:
        assert pe.FILE_HEADER.Machine == AMD64, path.name
        pe.parse_data_directories(directories=[DIRECTORY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        return {entry.name for entry in pe.DIRECTORY_ENTRY_EXPORT.symbols if entry.name}


def inspect_imports(root):
    system = Path(os.environ["SYSTEMROOT"]) / "System32"
    runtime = root / "runtime"
    libraries = runtime / "Lib/site-packages/shiboken6"
    members = [
        p
        for p in root.rglob("*")
        if (p.suffix.casefold() in {".exe", ".dll", ".pyd", ".com"} or p.name.casefold() == "soffice.bin")
        and p.is_file()
    ]
    package_names = {p.name.casefold() for p in members}
    required = defaultdict(set)
    outside = set()
    excluded = set()
    count = 0
    for path in members:
        with pefile.PE(str(path), fast_load=True) as pe:
            if pe.FILE_HEADER.Machine != AMD64:
                # Includes unused installer helpers and Office's x86 TWAIN shim.
                continue
            count += 1
            pe.parse_data_directories(directories=[DIRECTORY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
            for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", ()):
                name = entry.dll.decode("ascii").casefold()
                if name in VC_LIBS:
                    required[name].update(sym.name for sym in entry.imports)
                elif name.startswith(("api-ms-win-", "ext-ms-")) or name in package_names:
                    continue
                elif name == "jawt.dll" and path.name.lower() == "officebean.dll":
                    # The optional LibreOffice Java integration is never used.
                    excluded.add("Office Java bridge")
                else:
                    assert Path(name).name == name and (system / name).is_file(), (path.name, name)
                    outside.add(name)
    for name, symbols in required.items():
        local = exports(libraries / name)
        assert symbols <= local, (name, "missing VC symbols", len(symbols - local))
        if (runtime / name).exists():
            assert symbols <= exports(runtime / name), (name, "Python runtime")
    assert count and "msvcp140.dll" in required
    return {
        "x64_images": count,
        "vc_imports_checked": {name: len(symbols) for name, symbols in sorted(required.items())},
        "host_system32_names": len(outside),
        "optional_exclusions": sorted(excluded),
    }
