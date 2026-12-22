"""Contain external codecs and workers in a kill-on-close Windows job.

Workers wait for input until after assignment. This is lifetime and resource
isolation, not a restricted-token sandbox or network firewall.
"""

from __future__ import annotations

import ctypes as ct
import os
import signal
import subprocess

from .domain import Problem


class ProcessTree:
    def __init__(self, proc: subprocess.Popen, memory_mb=8192):
        self.proc = proc
        self.handle = None
        if os.name == "nt":
            self._windows(memory_mb)

    def _windows(self, memory_mb):
        from ctypes import wintypes as wt

        class Basic(ct.Structure):
            _fields_ = [
                ("ProcessTime", ct.c_int64),
                ("JobTime", ct.c_int64),
                ("LimitFlags", wt.DWORD),
                ("MinimumWorkingSetSize", ct.c_size_t),
                ("MaximumWorkingSetSize", ct.c_size_t),
                ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ct.c_size_t),
                ("PriorityClass", wt.DWORD),
                ("SchedulingClass", wt.DWORD),
            ]

        class Extended(ct.Structure):
            _fields_ = [
                ("BasicLimitInformation", Basic),
                ("IoInfo", ct.c_uint64 * 6),
                ("ProcessMemoryLimit", ct.c_size_t),
                ("JobMemoryLimit", ct.c_size_t),
                ("PeakProcessMemoryUsed", ct.c_size_t),
                ("PeakJobMemoryUsed", ct.c_size_t),
            ]

        self.api = kernel = ct.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = (ct.c_void_p, wt.LPCWSTR)
        kernel.CreateJobObjectW.restype = wt.HANDLE
        kernel.SetInformationJobObject.argtypes = (wt.HANDLE, ct.c_int, ct.c_void_p, wt.DWORD)
        kernel.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
        kernel.CloseHandle.argtypes = (wt.HANDLE,)
        kernel.TerminateJobObject.argtypes = (wt.HANDLE, wt.UINT)
        self.handle = kernel.CreateJobObjectW(None, None)
        limits = Extended()
        limits.BasicLimitInformation.LimitFlags = (
            0x2000 | 0x200 | 0x8
        )  # kill on close, job memory, process count
        limits.BasicLimitInformation.ActiveProcessLimit = 32
        limits.JobMemoryLimit = int(memory_mb) * 1024**2
        if (
            not self.handle
            or not kernel.SetInformationJobObject(self.handle, 9, ct.byref(limits), ct.sizeof(limits))
            or not kernel.AssignProcessToJobObject(self.handle, int(self.proc._handle))
        ):
            err = ct.get_last_error()
            self.close()
            raise Problem(
                "Windows could not create an isolated worker process.", "isolation", str(ct.WinError(err))
            )

    def stop(self):
        if self.handle:
            self.api.TerminateJobObject(self.handle, 1)
        elif self.proc.poll() is None:
            if os.name == "nt":
                self.proc.kill()
            else:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        self.proc.wait(timeout=10)

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None
