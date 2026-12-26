"""Start a download worker and read its events (the parent side of worker.py).

Each worker runs inside its own Windows Job Object created with
KILL_ON_JOB_CLOSE:

* ``kill()`` ends the worker and every process it started (ffmpeg) at once,
  which is how Cancel and Pause stop instantly (F09);
* if the app itself crashes, Windows closes the job handle and the workers die
  with it, so no orphaned downloads keep running.

No Qt here: the scheduler (M2.2) reads ``events()`` on a thread and forwards
them to the UI with signals.
"""

from __future__ import annotations

import ctypes
import json
import logging
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Iterator, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def app_command(*args: str) -> list[str]:
    """The command line that starts this app again, frozen exe or dev checkout."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "getthatvid", *args]


def worker_command(job_path: Path) -> list[str]:
    return app_command("--worker", str(job_path))


# --- Windows Job Objects ------------------------------------------------------------


class _IoCounters(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )
    ]  # fmt: skip


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


class JobObject:
    """A Windows Job Object that kills its processes when closed or killed."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if sys.platform != "win32":
            return
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
        ]  # fmt: skip
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32 = k32

        handle = k32.CreateJobObjectW(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            k32.CloseHandle(handle)
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle

    def assign(self, proc: subprocess.Popen[Any]) -> None:
        if self._handle is None:
            return
        if not self._k32.AssignProcessToJobObject(self._handle, int(proc._handle)):  # type: ignore[attr-defined]
            raise ctypes.WinError(ctypes.get_last_error())

    def terminate(self, exit_code: int = 1) -> None:
        if self._handle is not None:
            self._k32.TerminateJobObject(self._handle, exit_code)

    def close(self) -> None:
        if self._handle is not None:
            self._k32.CloseHandle(self._handle)
            self._handle = None


# --- the worker process ------------------------------------------------------------


class WorkerProcess:
    """A running worker. Iterate ``events()`` until it ends, then ``wait()``."""

    def __init__(self, job_path: Path, command: Sequence[str] | None = None) -> None:
        self.job_path = job_path
        self._job = JobObject()
        self.proc = subprocess.Popen(
            list(command or worker_command(job_path)),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        try:
            self._job.assign(self.proc)
        except OSError:
            self.proc.kill()
            raise
        # Drained on a thread so a chatty worker can't fill the pipe and block.
        self._stderr: deque[str] = deque(maxlen=50)
        self._stderr_thread = threading.Thread(target=self._drain_stderr, daemon=True)
        self._stderr_thread.start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self._stderr.append(raw.decode("utf-8", errors="replace").rstrip())

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr)

    @property
    def pid(self) -> int:
        return self.proc.pid

    def events(self) -> Iterator[dict[str, Any]]:
        """Parsed events, in order, until the worker's stdout closes. Lines that
        aren't JSON are logged and skipped, never fatal."""
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log.warning("Worker %s printed non-JSON: %s", self.pid, line[:200])
                continue
            if isinstance(event, dict) and "event" in event:
                yield event

    def cancel(self) -> None:
        """Ask politely (the worker exits on "cancel" or closed stdin)."""
        try:
            if self.proc.stdin:
                self.proc.stdin.write(b"cancel\n")
                self.proc.stdin.close()
        except OSError:
            pass

    def stop(self) -> None:
        """End a live recording and keep what was recorded (the worker then
        finishes the file and reports ``done``). No effect on other downloads'
        data: a non-live download treats it like a cancel."""
        try:
            if self.proc.stdin:
                self.proc.stdin.write(b"stop\n")
                self.proc.stdin.flush()
        except OSError:
            pass

    def kill(self) -> None:
        """Stop the worker and everything it started, now."""
        self._job.terminate()
        if self.proc.poll() is None:
            self.proc.kill()

    def wait(self, timeout: float | None = None) -> int:
        code = self.proc.wait(timeout)
        self._stderr_thread.join(timeout=5)
        self._job.close()
        return code

    def __enter__(self) -> WorkerProcess:
        return self

    def __exit__(self, *exc: object) -> None:
        if self.proc.poll() is None:
            self.kill()
        self.wait()
