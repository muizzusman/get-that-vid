"""Download history and its file actions (sweep_01.md M2.3, D9).

The scheduler writes an entry when a job finishes (``Store.complete_job``:
title, channel, video ID, files, size, date, and the JobSpec it used). This
module is what the History tab (M3.6) calls:

* ``open_file`` opens the file in its default app;
* ``show_in_folder`` opens Explorer with the file selected (or just the
  folder if the file was moved or deleted);
* ``redownload_spec`` gives the JobSpec to queue again, with the same options;
* ``delete`` removes entries, and with ``delete_files=True`` also sends their
  files to the Recycle Bin. Never a permanent delete: a mistake can be undone,
  and on a drive without a Recycle Bin Windows asks first.

The shell calls are injectable so tests don't open windows or touch the
user's Recycle Bin. No Qt here.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from collections.abc import Callable, Iterable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from getthatvid.core.jobspec import JobSpec
from getthatvid.services.store import HistoryEntry, Store

log = logging.getLogger(__name__)


class HistoryError(Exception):
    """A file action couldn't be done; ``str()`` is shown to the user."""


# --- Windows shell calls -------------------------------------------------------------


def open_with_default_app(path: Path) -> None:
    os.startfile(path)  # type: ignore[attr-defined]  # Windows only


def _shell32() -> ctypes.WinDLL:  # type: ignore[name-defined]
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD,
    ]  # fmt: skip
    return shell32


def item_id_list(path: Path) -> int | None:
    """The shell's ID for *path* (a PIDL), or None if the shell can't find it.
    The caller frees it with ILFree."""
    return _shell32().ILCreateFromPathW(str(path)) or None


def reveal_in_explorer(path: Path) -> None:
    """Open Explorer on *path*'s folder with *path* selected. Uses the shell API
    rather than ``explorer /select,``, which mangles names with commas."""
    shell32 = _shell32()
    pidl = shell32.ILCreateFromPathW(str(path))
    if not pidl:
        raise HistoryError(f"Windows couldn't find {path}")
    ole32 = ctypes.WinDLL("ole32")  # type: ignore[attr-defined]
    ole32.CoInitializeEx(None, 0x2)  # apartment-threaded; harmless if already initialised
    try:
        hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        if hr != 0:
            raise HistoryError(f"Windows couldn't open the folder (0x{hr & 0xFFFFFFFF:08X})")
    finally:
        shell32.ILFree(pidl)


class _SHFileOpStruct(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", ctypes.c_ushort),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


_FO_DELETE = 0x3
_FOF_SILENT = 0x4
_FOF_NOCONFIRMATION = 0x10
_FOF_ALLOWUNDO = 0x40
_FOF_NOERRORUI = 0x400
_FOF_WANTNUKEWARNING = 0x4000  # ask before deleting permanently (no Recycle Bin there)


def send_to_recycle_bin(path: Path) -> None:
    """Move *path* to the Recycle Bin. Raises HistoryError if Windows refuses
    (file open in a player, or the user declined a permanent delete)."""
    if sys.platform != "win32":  # pragma: no cover
        raise HistoryError("The Recycle Bin is only available on Windows")
    op = _SHFileOpStruct()
    op.wFunc = _FO_DELETE
    op.pFrom = str(path.resolve()) + "\0"  # the API wants a double-NUL-terminated list
    op.fFlags = (
        _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI | _FOF_WANTNUKEWARNING
    )
    shell32 = ctypes.WinDLL("shell32")  # type: ignore[attr-defined]
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFileOpStruct)]
    code = shell32.SHFileOperationW(ctypes.byref(op))
    if code != 0 or op.fAnyOperationsAborted:
        raise HistoryError(f"Couldn't move {path.name} to the Recycle Bin (code {code})")
    if path.exists():
        raise HistoryError(f"{path.name} is still there; it may be open in another app")


# --- the service ---------------------------------------------------------------------


@dataclass(frozen=True)
class DeleteResult:
    deleted: list[int]  # history entries removed
    kept: dict[int, str]  # entry -> why its files couldn't be recycled (entry kept)


class History:
    def __init__(
        self,
        store: Store,
        *,
        opener: Callable[[Path], None] = open_with_default_app,
        revealer: Callable[[Path], None] = reveal_in_explorer,
        recycler: Callable[[Path], None] = send_to_recycle_bin,
    ) -> None:
        self.store = store
        self._open = opener
        self._reveal = revealer
        self._recycle = recycler

    def entries(self, *, search: str = "", limit: int = 200, offset: int = 0) -> list[HistoryEntry]:
        return self.store.history(search=search, limit=limit, offset=offset)

    def get(self, entry_id: int) -> HistoryEntry:
        entry = self.store.get_history(entry_id)
        if entry is None:
            raise KeyError(entry_id)
        return entry

    @staticmethod
    def existing_files(entry: HistoryEntry) -> list[Path]:
        """The entry's files that are still where they were saved, subtitles included."""
        return [Path(f) for f in entry.files if Path(f).is_file()]

    @staticmethod
    def main_file(entry: HistoryEntry) -> Path | None:
        """The video or audio file (always listed first), if it's still there."""
        path = Path(entry.files[0]) if entry.files else None
        return path if path is not None and path.is_file() else None

    def open_file(self, entry_id: int) -> Path:
        entry = self.get(entry_id)
        path = self.main_file(entry)
        if path is None:
            raise HistoryError(
                f"“{entry.title}” isn't in its folder any more. It may have been moved or "
                "deleted; you can download it again."
            )
        self._open(path)
        return path

    def show_in_folder(self, entry_id: int) -> Path:
        """Select the file in Explorer; if it's gone, open the folder it was in."""
        entry = self.get(entry_id)
        path = self.main_file(entry)
        if path is not None:
            self._reveal(path)
            return path
        for f in entry.files:
            folder = Path(f).parent
            if folder.is_dir():
                self._open(folder)
                return folder
        raise HistoryError(f"The folder “{entry.title}” was saved to doesn't exist any more.")

    def redownload_spec(self, entry_id: int) -> JobSpec:
        """The JobSpec to queue again: the same video with the same options.
        The collision policy decides what happens to the existing file."""
        entry = self.get(entry_id)
        return entry.spec or JobSpec(video_id=entry.video_id, title=entry.title)

    def delete(self, entry_ids: Iterable[int], *, delete_files: bool = False) -> DeleteResult:
        """Remove entries. With *delete_files*, their files go to the Recycle Bin
        first; an entry whose files couldn't be recycled is kept, so nothing is
        lost track of."""
        deleted: list[int] = []
        kept: dict[int, str] = {}
        for eid in entry_ids:
            entry = self.store.get_history(eid)
            if entry is None:
                continue
            if delete_files:
                try:
                    for path in self.existing_files(entry):
                        self._recycle(path)
                except (HistoryError, OSError) as exc:
                    log.warning("Couldn't recycle files of history entry %s: %s", eid, exc)
                    kept[eid] = str(exc)
                    continue
            deleted.append(eid)
        self.store.delete_history(deleted)
        return DeleteResult(deleted, kept)
