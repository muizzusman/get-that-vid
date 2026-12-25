"""One running copy per user (sweep_01.md M3.1).

The first copy takes a named Windows mutex and listens on a local socket (a
named pipe). A second copy finds the mutex taken, sends its command-line URL
(or "" for "just show yourself") down the pipe and exits; the first copy
opens that URL and comes to the front. ``QUIT`` instead of a URL asks it to
close, for the installer (``--quit``, M6.3).

The mutex is the lock because on Windows two QLocalServers can listen on the
same pipe name at once, so the pipe alone can't tell who was first. Windows
releases the mutex when the process dies, so a crash never leaves a stale lock.
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from getthatvid import APP_ID

log = logging.getLogger(__name__)

QUIT = "--quit"  # can't be mistaken for a link: the command line takes it as an option
QUIT_TIMEOUT_S = 30.0

_ERROR_ALREADY_EXISTS = 183
_SYNCHRONIZE = 0x00100000
_ASFW_ANY = -1


def instance_key(app_home: Path) -> str:
    """A name unique to this user's app folder (tests use their own folders)."""
    digest = hashlib.sha256(str(app_home).lower().encode("utf-8")).hexdigest()[:16]
    return f"{APP_ID}-{digest}"


class _Mutex:
    def __init__(self, name: str) -> None:
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self._k32.CreateMutexW.restype = wintypes.HANDLE
        self._k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self._k32.CreateMutexW(None, False, name)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        self.existed = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS  # type: ignore[attr-defined]

    def close(self) -> None:
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None


class _Process:
    """Another process, held so its end can be waited for."""

    def __init__(self, pipe: int) -> None:
        """The process at the other end of the named pipe handle *pipe*."""
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        self._k32.OpenProcess.restype = wintypes.HANDLE
        self._k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self._k32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._k32.GetNamedPipeServerProcessId.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG),
        ]  # fmt: skip
        pid = wintypes.ULONG()
        self._k32.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid))
        self._handle = self._k32.OpenProcess(_SYNCHRONIZE, False, pid.value)

    def wait(self, timeout_s: float) -> bool:
        """True once it has ended (or was already gone)."""
        if not self._handle:
            return True
        ended = self._k32.WaitForSingleObject(self._handle, int(timeout_s * 1000)) == 0
        self._k32.CloseHandle(self._handle)
        self._handle = None
        return ended


class SingleInstance(QObject):
    """``acquire()`` -> True in the first copy, which then gets
    ``message_received(url)``; in a later copy, call ``send(url)`` and exit."""

    message_received = Signal(str)

    def __init__(self, key: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.key = key
        self._mutex: _Mutex | None = None
        self._server: QLocalServer | None = None
        self._buffers: dict[QLocalSocket, bytes] = {}
        self._receiver: _Process | None = None  # who got the last send()

    @property
    def is_primary(self) -> bool:
        return self._server is not None

    def acquire(self) -> bool:
        if sys.platform == "win32":
            self._mutex = _Mutex(f"Local\\{self.key}")
            if self._mutex.existed:
                self._mutex.close()
                self._mutex = None
                return False
        else:  # pragma: no cover - the app is Windows-only; keeps dev on other OSes working
            probe = QLocalSocket()
            probe.connectToServer(self.key)
            if probe.waitForConnected(200):
                probe.disconnectFromServer()
                return False
            QLocalServer.removeServer(self.key)
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.key):
            log.warning("Single-instance server didn't start: %s", server.errorString())
            # Still the primary (we hold the mutex); a second copy just can't hand over.
        server.newConnection.connect(self._accept)
        self._server = server
        return True

    def send(self, message: str, timeout_s: float = 5.0) -> bool:
        """Hand *message* to the first copy. Retries while it is still starting."""
        if sys.platform == "win32":
            # Let the first copy bring its window to the front (Windows only
            # allows that to the app the user is interacting with: us).
            ctypes.windll.user32.AllowSetForegroundWindow(_ASFW_ANY)  # type: ignore[attr-defined]
        deadline = time.monotonic() + timeout_s
        while True:
            sock = QLocalSocket()
            sock.connectToServer(self.key)
            if sock.waitForConnected(500):
                if sys.platform == "win32":
                    self._receiver = _Process(int(sock.socketDescriptor()))
                sock.write(message.encode("utf-8") + b"\n")
                # The write completes once the first copy reads it, which can
                # take longer than one wait; waitForBytesWritten's result alone
                # isn't reliable, so wait until nothing is left or time is up.
                write_deadline = time.monotonic() + 3
                while sock.bytesToWrite() and time.monotonic() < write_deadline:
                    sock.waitForBytesWritten(250)
                ok = sock.bytesToWrite() == 0
                sock.disconnectFromServer()
                if sock.state() != QLocalSocket.LocalSocketState.UnconnectedState:
                    sock.waitForDisconnected(1000)
                return ok
            if time.monotonic() >= deadline:
                log.warning("Couldn't reach the running copy: %s", sock.errorString())
                return False
            time.sleep(0.1)

    def quit_running(self, timeout_s: float = QUIT_TIMEOUT_S) -> bool:
        """Close the running copy, if any, and wait until its process has ended,
        so its files can be replaced. False if it is still there."""
        if self.acquire():
            self.close()
            return True
        if not self.send(QUIT):
            return False
        return self._receiver is None or self._receiver.wait(timeout_s)

    def close(self) -> None:
        for sock in list(self._buffers):
            self._drop(sock)
        if self._server is not None:
            self._server.close()
            self._server.deleteLater()
            self._server = None
        if self._mutex is not None:
            self._mutex.close()
            self._mutex = None

    def _accept(self) -> None:
        assert self._server is not None
        while (sock := self._server.nextPendingConnection()) is not None:
            self._buffers[sock] = b""
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._done(s))

    def _read(self, sock: QLocalSocket) -> None:
        if sock not in self._buffers:
            return
        self._buffers[sock] += bytes(sock.readAll().data())
        *lines, rest = self._buffers[sock].split(b"\n")
        self._buffers[sock] = rest
        for line in lines:
            self.message_received.emit(line.decode("utf-8", errors="replace").strip())

    def _done(self, sock: QLocalSocket) -> None:
        if sock not in self._buffers:
            return
        self._read(sock)
        rest = self._buffers.get(sock, b"")
        self._drop(sock)
        if rest.strip():
            self.message_received.emit(rest.decode("utf-8", errors="replace").strip())

    def _drop(self, sock: QLocalSocket) -> None:
        """Forget a connection; disconnect first so no signal reaches a deleted socket."""
        self._buffers.pop(sock, None)
        sock.readyRead.disconnect()
        sock.disconnected.disconnect()
        sock.abort()
        sock.deleteLater()
