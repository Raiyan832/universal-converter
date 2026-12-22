"""Exercise the actual Windows GUI launcher on a private non-interactive desktop."""

from __future__ import annotations

import ctypes as ct
import subprocess
import time
import uuid
from ctypes import wintypes as w
from pathlib import Path

import psutil


class Startup(ct.Structure):
    _fields_ = [
        ("size", w.DWORD),
        ("reserved", w.LPWSTR),
        ("desktop", w.LPWSTR),
        ("title", w.LPWSTR),
        ("position_and_flags", w.DWORD * 8),
        ("show", w.WORD),
        ("reserved_size", w.WORD),
        ("data", w.LPVOID),
        ("stdin", w.HANDLE),
        ("stdout", w.HANDLE),
        ("stderr", w.HANDLE),
    ]


class ProcessInfo(ct.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def start(root, name, sample, work, env):
    # subprocess.STARTUPINFO.copy discards lpDesktop in Python 3.12.
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateProcessW
    create.argtypes = [
        w.LPCWSTR,
        w.LPWSTR,
        w.LPVOID,
        w.LPVOID,
        w.BOOL,
        w.DWORD,
        w.LPVOID,
        w.LPCWSTR,
        ct.POINTER(Startup),
        ct.POINTER(ProcessInfo),
    ]
    create.restype = w.BOOL
    close = kernel.CloseHandle
    close.argtypes = [w.HANDLE]
    close.restype = w.BOOL
    startup = Startup(size=ct.sizeof(Startup), desktop=name)
    process = ProcessInfo()
    binary = str(root / "Universal Converter.exe")
    command = ct.create_unicode_buffer(subprocess.list2cmdline([binary, sample.name]))
    block = ct.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0")
    if not create(
        binary,
        command,
        None,
        None,
        False,
        0x0400 | subprocess.CREATE_NO_WINDOW,
        block,
        str(work),
        ct.byref(startup),
        ct.byref(process),
    ):
        raise ct.WinError(ct.get_last_error())
    try:
        return psutil.Process(process.pid)
    finally:
        close(process.thread)
        close(process.process)


def check(root, work, env, sample):
    user = ct.WinDLL("user32", use_last_error=True)
    enum_proc = ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def bind(name, result, *args):
        fn = getattr(user, name)
        fn.restype = result
        fn.argtypes = args
        return fn

    create = bind("CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID)
    close = bind("CloseDesktop", w.BOOL, w.HANDLE)
    enum = bind("EnumDesktopWindows", w.BOOL, w.HANDLE, enum_proc, w.LPARAM)
    window_pid = bind("GetWindowThreadProcessId", w.DWORD, w.HWND, ct.POINTER(w.DWORD))
    get_title = bind("GetWindowTextW", ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
    get_class = bind("GetClassNameW", ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
    visible = bind("IsWindowVisible", w.BOOL, w.HWND)
    post = bind("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    name = "UC-Test-" + uuid.uuid4().hex
    # Only read objects, create windows and enumerate on this new, never-switched desktop.
    desktop = create(name, None, None, 0, 0x0001 | 0x0002 | 0x0040, None)
    if not desktop:
        raise ct.WinError(ct.get_last_error())
    launcher = None
    try:
        windows = []

        @enum_proc
        def collect(hwnd, unused):
            if visible(hwnd):
                pid = w.DWORD()
                window_pid(hwnd, ct.byref(pid))
                title = ct.create_unicode_buffer(256)
                klass = ct.create_unicode_buffer(120)
                get_title(hwnd, title, len(title))
                get_class(hwnd, klass, len(klass))
                windows.append((hwnd, pid.value, title.value, klass.value))
            return True

        launcher = start(root, name, sample, work, env)
        started = time.monotonic()
        runtime = root / "runtime" / "pythonw.exe"
        while launcher.is_running() and time.monotonic() - started < 30:
            windows.clear()
            enum(desktop, collect, 0)
            for hwnd, pid, title, klass in windows:
                if title != "Universal Converter" or not klass.startswith("Qt"):
                    continue
                child = psutil.Process(pid)
                if child.ppid() != launcher.pid or Path(child.exe()) != runtime:
                    raise RuntimeError("Unexpected GUI process")
                assert str(sample) in child.cmdline(), "Launcher lost the relative Unicode input path"
                elapsed = round(time.monotonic() - started, 3)
                if not post(hwnd, 0x0010, 0, 0):  # WM_CLOSE, app window on this desktop only
                    raise ct.WinError(ct.get_last_error())
                if launcher.wait(timeout=75):
                    raise RuntimeError("Desktop launcher returned a failure")
                return {"window": klass, "seconds_to_window": elapsed, "closed": True}
            time.sleep(0.05)
        raise RuntimeError(
            f"Could not open the packaged Qt window. Running {launcher.is_running()}, "
            f"classes {[x[3] for x in windows]}"
        )
    finally:
        if launcher is not None and launcher.is_running():
            children = launcher.children(recursive=True)
            launcher.terminate()
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(children, timeout=10)
            launcher.wait(timeout=10)
        close(desktop)
