"""Build a private libarchive DLL from pinned sources and a private Windows toolchain."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

if __package__:
    from .research_assets import CACHE, digest, fetch
else:
    from research_assets import CACHE, digest, fetch

ROOT = Path(__file__).resolve().parents[1]

VERSION = "3.8.11"
RECIPE = "uc1"
TOOLCHAIN = "llvm-mingw-20261202-ucrt-x86_64"
ZLIB = "1.4"
SOURCES = {
    "libarchive": (
        f"https://github.com/libarchive/libarchive/releases/download/v{VERSION}/libarchive-{VERSION}.zip",
        "647cd02966d99033498955d9f6227cffa6e83899acc11b50afaaea3cbe8861bc",
    ),
    "zlib": (
        "https://zlib.net/zlib14.zip",
        "38bc7ed1c8ac3c870a159623deacf74a46c393ae1ad23f1dca1ed8e272deb058",
    ),
    "llvm": (
        f"https://github.com/mstorsjo/llvm-mingw/releases/download/20261202/{TOOLCHAIN}.zip",
        "89853ceeae5863c9e69b13576d0da910b586aff5b250a3a4c2951cd71b497158",
    ),
}
WHEELS = {
    "cmake": ("4.5.1", "0ed06e4d5cee956328663a33ad6b76f0ec36a8df611dba8b212c282776263fdb"),
    "ninja": ("1.13.2", "1293f4078278b70d0ee4b6cc8f3a9e030656c9b2f59909970343c4fe76070118"),
}
WORK = ROOT / "build" / "native"
DEST = ROOT / "tools" / "libarchive"


def acquire(allow_download):
    CACHE.mkdir(exist_ok=True, parents=True)
    packages = {}
    for name, (url, sha) in {**SOURCES, **WHEELS}.items():
        if name in WHEELS:
            path = CACHE / f"{name}-{url}-py3-none-win_amd64.whl"
            if allow_download and not path.exists():
                with urllib.request.urlopen(
                    f"https://pypi.org/pypi/{name}/{url}/json", timeout=45
                ) as response:
                    metadata = json.load(response)
                url = next(
                    u["url"]
                    for u in metadata["urls"]
                    if u["filename"] == path.name
                    and u["digests"]["sha256"] == sha
                    and u["url"].startswith("https://files.pythonhosted.org/")
                )
        else:
            path = CACHE / url.rsplit("/", 1)[1]
        if not path.exists() and allow_download:
            fetch(url, path, sha, limit=220 << 20)
        if not path.is_file() or digest(path) != sha:
            raise RuntimeError(
                f"Missing or changed {name} dependency. Use --download for missing archives."
            )
        packages[name] = path
    return packages


def unpack(packages, work):
    roots = {}
    for name, src in packages.items():
        folder = work / name
        print("Preparing", name, flush=True)
        folder.mkdir()
        with zipfile.ZipFile(src) as archive:
            for entry in archive.infolist():
                if Path(entry.filename).anchor or ".." in Path(entry.filename).parts:
                    raise ValueError("Unexpected path in build input")
            archive.extractall(folder)
        roots[name] = folder
    return roots


def check_stored_crc(archive):
    """Finish the sequential RAR4 stored-file integrity check before the early EOF."""
    path = archive / "libarchive" / "archive_read_support_format_rar.c"
    source = path.read_text("utf-8")
    anchor = "    (unsigned)bytes_avail);\n  return (ARCHIVE_OK);\n}\n\nstatic int\nread_data_compressed("
    if source.count(anchor) != 1:
        raise RuntimeError("Review libarchive stored-file CRC handling before upgrading")
    check = """  /* Universal Converter uc1 uses sequential reads only. */
  if (rar->offset_seek == rar->unp_size && !(rar->file_flags & FHD_SPLIT_AFTER)
      && rar->file_crc != rar->crc_calculated) {
    archive_set_error(&a->archive, ARCHIVE_ERRNO_FILE_FORMAT, "File CRC error");
    return (ARCHIVE_FAILED);
  }
"""
    path.write_text(
        source.replace(anchor, anchor.replace("  return", check + "  return")), "utf-8", newline="\n"
    )


def verify(folder=DEST):
    meta = json.loads((folder / "build.json").read_text("utf-8"))
    if (
        meta.get("recipe") != RECIPE
        or meta["version"] != VERSION
        or meta["inputs"] != {k: v[1] for k, v in {**SOURCES, **WHEELS}.items()}
    ):
        raise RuntimeError("libarchive package mismatch. Provision in a fresh folder.")
    pins = json.loads((ROOT / "converter/assets/archive.json").read_text("utf-8"))
    for name, expected in pins.items():
        if digest(folder / name) != expected:
            raise RuntimeError(
                f"Private reader {name} differs from the verified build. Review before updating pins."
            )
    return meta


def build(packages, work, destination=DEST):
    dirs = unpack(packages, work)
    cmake = dirs["cmake"] / "cmake/data/bin/cmake.exe"
    ninja = next(dirs["ninja"].rglob("ninja.exe"))
    llvm = dirs["llvm"] / TOOLCHAIN / "bin"
    archive = dirs["libarchive"] / f"libarchive-{VERSION}"
    zlib = dirs["zlib"] / f"zlib-{ZLIB}"
    check_stored_crc(archive)
    zbuild = work / "compile-zlib"
    abuild = work / "compile-archive"
    stage = work / "install"
    log = WORK / (work.name + ".log")
    print("Build log", log, flush=True)
    system = Path(os.environ["SystemRoot"])
    env = dict(
        os.environ,
        PATH=os.pathsep.join(map(str, [llvm, ninja.parent, cmake.parent, system / "System32", system])),
        SOURCE_DATE_EPOCH="1796083200",
        TEMP=str(work),
        TMP=str(work),
    )
    tools = [
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_MAKE_PROGRAM={ninja.as_posix()}",
        "-DCMAKE_C_COMPILER=x86_64-w64-mingw32-clang.exe",
        "-DCMAKE_RC_COMPILER=x86_64-w64-mingw32-windres.exe",
        f'-DCMAKE_C_FLAGS=-ffile-prefix-map="{work.as_posix()}=."',
        "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,--no-insert-timestamp,--strip-all",
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF",
    ]

    def run(*args):
        with log.open("ab") as out:
            command = [str(cmake), *map(str, args)]
            status = subprocess.run(
                command,
                stdout=out,
                stderr=subprocess.STDOUT,
                env=env,
                cwd=work,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=600,
            )
        if status.returncode:
            raise RuntimeError("Native build failed. See " + str(log))

    print("Building static zlib", flush=True)
    run(
        "-S",
        zlib,
        "-B",
        zbuild,
        *tools,
        "-DZLIB_BUILD_TESTING=OFF",
        "-DZLIB_BUILD_SHARED=OFF",
        "-DZLIB_BUILD_STATIC=ON",
        "-DZLIB_INSTALL=ON",
        f"-DCMAKE_INSTALL_PREFIX={stage.as_posix()}",
    )
    run("--build", zbuild, "--target", "install", "--parallel", 4)
    library = next((stage / "lib").glob("*.a"))
    print("Configuring libarchive", flush=True)
    disabled = (
        "WERROR MBEDTLS NETTLE OPENSSL MD LIBB2 LZ4 LZO LZMA ZSTD BZip2 LIBXML2 BSDXML EXPAT "
        "PCREPOSIX PCRE2POSIX LIBGCC TAR CPIO CAT UNZIP XATTR ACL ICONV TEST COVERAGE INSTALL"
    ).split()
    run(
        "-S",
        archive,
        "-B",
        abuild,
        *tools,
        "-DBUILD_SHARED_LIBS=ON",
        "-DENABLE_ZLIB=ON",
        "-DPOSIX_REGEX_LIB=NONE",
        f"-DZLIB_INCLUDE_DIR={(stage / 'include').as_posix()}",
        f"-DZLIB_LIBRARY={library.as_posix()}",
        *[f"-DENABLE_{item}=OFF" for item in disabled],
    )
    print("Compiling libarchive", flush=True)
    run("--build", abuild, "--target", "archive", "--parallel", 4)
    dll = next(abuild.rglob("*archive.dll"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        target = Path(scratch) / "libarchive"
        target.mkdir()
        shutil.copy2(dll, target / "archive.dll")
        shutil.copy2(archive / "COPYING", target / "COPYING.txt")
        shutil.copy2(zlib / "LICENSE", target / "ZLIB.txt")
        meta = dict(
            version=VERSION,
            recipe=RECIPE,
            zlib=ZLIB,
            sha256=digest(dll),
            inputs={k: v[1] for k, v in {**SOURCES, **WHEELS}.items()},
        )
        (target / "build.json").write_text(json.dumps(meta, indent=2) + "\n", "utf-8")
        verify(target)
        target.rename(destination)
    print("Built", destination / "archive.dll", meta["sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--fetch-only", action="store_true")
    args = parser.parse_args()
    if args.fetch_only:
        acquire(args.download)
    elif DEST.exists():
        print("Verified private libarchive", verify()["version"])
    else:
        packages = acquire(args.download)
        WORK.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORK) as work:
            build(packages, Path(work))


if __name__ == "__main__":
    main()
