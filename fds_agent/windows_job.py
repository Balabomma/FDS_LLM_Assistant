"""Ending a program with everything it started, on Windows."""

from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes

import psutil

from .tools import ToolError

CREATE_SUSPENDED = 0x4


class WindowsJob:
    """A Windows job object: holds a process and all its descendants, and ends them together.

    Following parent ids is not enough: Intel MPI's launcher exits after starting its proxy, which then
    cannot be found from mpiexec. Closing the job, also if this program dies, ends whatever is left in it.
    """

    KILL_ON_CLOSE, EXTENDED_LIMITS, ACCOUNTING = 0x2000, 9, 1

    def __init__(self):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.restype = wintypes.HANDLE
        self.handle = wintypes.HANDLE(self.api.CreateJobObjectW(None, None))
        limits = _ExtendedLimits()
        limits.LimitFlags = self.KILL_ON_CLOSE
        self._check(self.handle.value)
        self._check(self.api.SetInformationJobObject(self.handle, self.EXTENDED_LIMITS, ctypes.byref(limits),
                                                     ctypes.sizeof(limits)))

    @staticmethod
    def _check(ok) -> None:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def start(self, args: list[str], **popen) -> subprocess.Popen:
        """Start a program in the job, suspended first, so that nothing can be launched before the job holds it."""
        proc = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW | CREATE_SUSPENDED, **popen)
        try:
            self._check(self.api.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(proc._handle))))
            psutil.Process(proc.pid).resume()
        except BaseException:
            proc.kill()
            raise
        return proc

    def active(self) -> int:
        """Number of processes still running in the job."""
        info = _Accounting()
        self._check(self.api.QueryInformationJobObject(self.handle, self.ACCOUNTING, ctypes.byref(info),
                                                       ctypes.sizeof(info), None))
        return info.ActiveProcesses

    def kill(self, timeout: float = 10.0) -> None:
        """End everything in the job and wait until it is gone."""
        self._check(self.api.TerminateJobObject(self.handle, 1))
        end = time.monotonic() + timeout
        while self.active():
            if time.monotonic() > end:
                raise ToolError("some FDS processes could not be stopped")
            time.sleep(0.05)

    def __enter__(self) -> "WindowsJob":
        return self

    def __exit__(self, *exc) -> None:
        self.api.CloseHandle(self.handle)


class _ExtendedLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION, flattened."""
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
                ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION."""
    _fields_ = [("Times", ctypes.c_int64 * 4), ("TotalPageFaultCount", wintypes.DWORD),
                ("TotalProcesses", wintypes.DWORD), ("ActiveProcesses", wintypes.DWORD),
                ("TotalTerminatedProcesses", wintypes.DWORD)]
