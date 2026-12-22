"""Process containment for runner processes and the cross-process single-instance lock.

Windows: each runner is assigned to its own Job Object with ``KILL_ON_JOB_CLOSE``. The launcher
holds the only handle, so the runner and the Holodeck.exe it starts (children inherit the job)
are killed when the launcher kills the job, closes it, or dies. Terminating a job reaches only
its members, never another project's Holodeck process (no ``taskkill /T``).
POSIX: the runner gets its own session; the process group is killed.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
from pathlib import Path

JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def popen_options():
    """Keyword arguments for ``subprocess.Popen`` matching :class:`ProcessGroup`."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


if os.name == "nt":
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.OpenProcess.restype = wintypes.HANDLE


class ProcessGroup:
    """Kill-on-close container of one runner process (and its children)."""

    def __init__(self, process):
        self.process = process
        self.job = None
        if os.name == "nt":
            self.job = self._create_job()
            handle = wintypes.HANDLE(int(process._handle))
            if not _kernel32.AssignProcessToJobObject(self.job, handle):
                self.close()
                raise OSError(ctypes.get_last_error(), "AssignProcessToJobObject failed")

    @staticmethod
    def _create_job():
        job = _kernel32.CreateJobObjectW(None, None)
        if not job:
            raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = _kernel32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            _kernel32.CloseHandle(job)
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")
        return job

    def kill(self):
        """Kill every member of this runner's group (only processes this launcher started)."""
        if os.name == "nt":
            if self.job:
                _kernel32.TerminateJobObject(self.job, 1)
        elif self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def close(self):
        """Release the group; on Windows this kills members that are still running."""
        if os.name == "nt" and self.job:
            _kernel32.CloseHandle(self.job)
            self.job = None


def pid_alive(pid):
    """True if a process with ``pid`` is running (never signals or terminates it)."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            ok = _kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class InstanceLock:
    """Exclusive lock file: one HoloEnergy HoloOcean run per machine, across processes.

    The file records the owning launcher PID; a lock whose owner is no longer running is
    stale and is taken over.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.held = False

    def owner(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def acquire(self, info):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                owner = self.owner() or {}
                if pid_alive(owner.get("launcher_pid")):
                    return False
                self.path.unlink(missing_ok=True)  # stale: its launcher is gone
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"launcher_pid": os.getpid(), **info}, handle)
            self.held = True
            return True
        return False

    def release(self):
        if self.held:
            self.path.unlink(missing_ok=True)
            self.held = False
