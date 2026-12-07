"""Overall download progress on the app's taskbar button (sweep_01.md M3.5).

Qt 6 dropped QWinTaskbarProgress, and comtypes isn't a dependency, so this
calls Windows' ``ITaskbarList3`` through its vtable with ctypes. Anything that
goes wrong (no taskbar, Explorer restarting, not Windows) turns it into a
no-op: a progress bar must never break the app.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import uuid
from ctypes import wintypes
from enum import IntEnum

log = logging.getLogger(__name__)

_CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
_IID_ITASKBAR_LIST3 = "{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF}"
_CLSCTX_INPROC_SERVER = 1
# vtable slots: IUnknown 0-2, ITaskbarList 3-7, ITaskbarList2 8, ITaskbarList3 9+
_RELEASE, _HR_INIT, _SET_PROGRESS_VALUE, _SET_PROGRESS_STATE = 2, 3, 9, 10


class TaskbarState(IntEnum):
    NONE = 0  # no progress shown
    INDETERMINATE = 1
    NORMAL = 2  # green
    ERROR = 4  # red
    PAUSED = 8  # yellow


class _GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_byte * 16)]

    @classmethod
    def parse(cls, text: str) -> _GUID:
        g = cls()
        ctypes.memmove(g.data, uuid.UUID(text).bytes_le, 16)
        return g


class TaskbarProgress:
    """``set(state, fraction)`` for one window (by its HWND)."""

    def __init__(self, hwnd: int) -> None:
        self.hwnd = hwnd
        self._ptr: ctypes.c_void_p | None = None
        self.last: tuple[TaskbarState, int | None] = (TaskbarState.NONE, None)
        if sys.platform != "win32":  # pragma: no cover - Windows-only app
            return
        try:
            self._ptr = self._create()
        except OSError as exc:
            log.info("Taskbar progress unavailable: %s", exc)
            self._ptr = None

    @property
    def available(self) -> bool:
        return self._ptr is not None

    def _create(self) -> ctypes.c_void_p:
        ole32 = ctypes.WinDLL("ole32")  # type: ignore[attr-defined]
        ole32.CoInitializeEx(None, 2)  # apartment-threaded; harmless if Qt already did it
        ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(
            ctypes.byref(_GUID.parse(_CLSID_TASKBAR_LIST)),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(_GUID.parse(_IID_ITASKBAR_LIST3)),
            ctypes.byref(ptr),
        )
        if hr != 0 or not ptr.value:
            raise OSError(f"CoCreateInstance failed (0x{hr & 0xFFFFFFFF:08x})")
        self._ptr = ptr
        if self._call(_HR_INIT, ctypes.HRESULT) != 0:
            raise OSError("ITaskbarList3.HrInit failed")
        return ptr

    def _call(self, slot: int, restype: type, *args: tuple[type, object]) -> int:
        assert self._ptr is not None
        vtable = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *(t for t, _ in args))  # type: ignore[attr-defined]
        return int(proto(vtable[slot])(self._ptr, *(v for _, v in args)) or 0)

    def set(self, state: TaskbarState, fraction: float | None = None) -> None:
        value = None if fraction is None else round(max(0.0, min(1.0, fraction)) * 1000)
        if (state, value) == self.last:
            return
        self.last = (state, value)
        if self._ptr is None:
            return
        try:
            hwnd = (wintypes.HWND, self.hwnd)
            self._call(_SET_PROGRESS_STATE, ctypes.HRESULT, hwnd, (ctypes.c_int, int(state)))
            if value is not None and state in (TaskbarState.NORMAL, TaskbarState.PAUSED,
                                               TaskbarState.ERROR):  # fmt: skip
                self._call(
                    _SET_PROGRESS_VALUE,
                    ctypes.HRESULT,
                    hwnd,
                    (ctypes.c_ulonglong, value),
                    (ctypes.c_ulonglong, 1000),
                )
        except OSError as exc:  # e.g. Explorer restarted
            log.info("Taskbar progress failed: %s", exc)

    def close(self) -> None:
        if self._ptr is not None:
            try:
                self.set(TaskbarState.NONE)
                self._call(_RELEASE, ctypes.c_ulong)
            except OSError:
                pass
            self._ptr = None


__all__ = ["TaskbarProgress", "TaskbarState"]
