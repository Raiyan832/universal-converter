"""Materialize a private LibreOffice tree from a pinned MSI, without installing it.

Windows CPython 3.12 only. No Windows Installer actions are run. We read the
directory/file tables and only map entries rooted at INSTALLLOCATION.
"""

import argparse
import hashlib
import msilib
import os
import shutil
import subprocess
from pathlib import Path

import olefile
from research_assets import CACHE, OFFICE_HASH, download_office

ROOT = Path(__file__).resolve().parents[1]


def sql(db, stmt):
    view = db.OpenView(stmt)
    view.Execute(None)
    while row := view.Fetch():
        yield [row.GetString(i) for i in range(1, row.GetFieldCount() + 1)]
    view.Close()


def long_name(name):
    return name.split(":")[0].split("|")[-1]


def extract(target, allow_download):
    path = CACHE / "LibreOffice.msi"
    if not path.is_file() and allow_download:
        download_office()
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != OFFICE_HASH:
            raise RuntimeError("LibreOffice SHA-256 mismatch")
    db = msilib.OpenDatabase(str(path), msilib.MSIDBOPEN_READONLY)
    dirs = {key: (parent, long_name(name)) for key, parent, name in sql(db, "SELECT * FROM Directory")}
    components = {k: d for k, _, d, *_ in sql(db, "SELECT * FROM Component")}
    unpacked = CACHE / "lo-cab"
    unpacked.mkdir(exist_ok=True)
    if not (unpacked / ".complete").is_file():
        cabinet = CACHE / "lo.cab"
        with olefile.OleFileIO(str(path)) as ole:
            streams = [entry for entry in ole.listdir() if ole.get_size(entry) > 300_000_000]
            if len(streams) != 1:
                raise RuntimeError("Unexpected cabinet structure")
            with ole.openstream(streams[0]) as src, cabinet.open("wb") as dest:
                shutil.copyfileobj(src, dest, 1 << 20)
        print("Reading cabinet…", flush=True)
        exe = Path(os.environ["SystemRoot"]) / "System32" / "expand.exe"
        subprocess.run(
            [str(exe), str(cabinet), "-F:*", str(unpacked)],
            stdout=subprocess.DEVNULL,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        (unpacked / ".complete").touch()
    target.mkdir(parents=True, exist_ok=True)
    count = size = 0
    for file_id, component, name, file_size, *_ in sql(db, "SELECT * FROM File"):
        key = components[component]
        parts = []
        while key and key != "INSTALLLOCATION":
            key, dirname = dirs[key]
            parts.insert(0, dirname)
        if key != "INSTALLLOCATION":
            continue
        relative = Path(*parts) / long_name(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Unexpected MSI path")
        dst = target / relative
        src = unpacked / file_id
        if not src.is_file() or src.stat().st_size != int(file_size):
            raise RuntimeError(f"Missing or incomplete {file_id}")
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(src, dst)
            except OSError:
                shutil.copyfile(src, dst)
        count += 1
        size += src.stat().st_size
    if count < 10000 or not (target / "program" / "soffice.exe").is_file():
        raise RuntimeError("Incomplete private Office tree")
    print(count, "files,", size, "bytes placed under", target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "tools" / "LibreOffice")
    parser.add_argument(
        "--download", action="store_true", help="Allow downloading the pinned TDF distribution"
    )
    args = parser.parse_args()
    extract(args.output, args.download)
