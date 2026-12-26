"""Keeps yt-dlp up to date while the app runs (M7.1).

Checks shortly after launch, then looks every hour whether a day has passed,
since the app can stay in the tray for weeks. The work is on a background
thread; after an update this process switches too, once no lookup is running.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from getthatvid.config import EngineChannel, Settings
from getthatvid.core import ytdlp_runtime
from getthatvid.services.ytdlp_updater import Outcome, Result, Updater

log = logging.getLogger(__name__)

FIRST_CHECK_MS = 5_000  # let the window and the first lookup go first
LOOK_AGAIN_MS = 60 * 60 * 1000


def describe(result: Result) -> str:
    if result.outcome is Outcome.UPDATED:
        return f"Now using version {result.version}."
    if result.outcome is Outcome.CURRENT:
        return f"Version {result.version} is up to date."
    if result.outcome is Outcome.REJECTED:
        return (
            f"Version {result.version} doesn't work with this version of the app, so the "
            "current one stays in use."
        )
    if result.outcome is Outcome.FAILED:
        return "Couldn't check for updates. The current version still works; try again later."
    return ""


class EngineUpdates(QObject):
    changed = Signal()  # busy, status or version
    finished = Signal(object)  # Result
    _done = Signal(object)  # from the thread

    def __init__(
        self,
        updater: Updater,
        settings: Callable[[], Settings],
        parent: QObject | None = None,
        *,
        activate: Callable[..., Any] = ytdlp_runtime.activate,
    ) -> None:
        super().__init__(parent)
        self.updater = updater
        self.status = ""
        self._settings = settings
        self._activate = activate
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._done.connect(self._finish)
        self._timer = QTimer(self)
        self._timer.setInterval(LOOK_AGAIN_MS)
        self._timer.timeout.connect(self.check_if_due)

    # --- state ---

    @property
    def busy(self) -> bool:
        return self._thread is not None

    @property
    def version(self) -> str:
        return ytdlp_runtime.active().version

    @property
    def previous(self) -> str | None:
        return self.updater.previous_version()

    # --- actions ---

    def start(self) -> None:
        self._timer.start()
        QTimer.singleShot(FIRST_CHECK_MS, self.check_if_due)

    def check_if_due(self) -> None:
        settings = self._settings()
        if self.busy or not settings.ytdlp_auto_update:
            return
        channel = settings.ytdlp_channel
        if self.updater.due(channel):
            self._run(lambda: self.updater.update(channel, self._cancel), "")

    def check_now(self, channel: EngineChannel) -> None:
        self._run(
            lambda: self.updater.update(channel, self._cancel, manual=True), "Checking for updates…"
        )

    def go_back(self) -> None:
        def work() -> Result:
            self.updater.go_back()
            return Result(Outcome.UPDATED)

        self._run(work, "Switching…")

    def _run(self, work: Callable[[], Result], status: str) -> None:
        if self.busy or self._cancel.is_set():
            return

        def run() -> None:
            try:
                result = work()
                if result.outcome is Outcome.UPDATED:
                    engine = self._activate(self.updater.root, self._cancel)
                    log.info("The app now uses yt-dlp %s", engine.version)
                    result = replace(result, version=engine.version)
            except Exception as exc:  # a bug here must not leave it "busy" forever
                log.exception("Updating yt-dlp failed")
                result = Result(Outcome.FAILED, detail=str(exc))
            if not self._cancel.is_set():
                self._done.emit(result)

        self._thread = threading.Thread(target=run, name="ytdlp-update", daemon=True)
        self.status = status
        self._thread.start()
        self.changed.emit()

    def _finish(self, result: Result) -> None:
        self._thread = None
        self.status = describe(result)
        self.changed.emit()
        self.finished.emit(result)

    def stop(self, wait_s: float = 3.0) -> None:
        """At exit. A running health check ends with its process."""
        self._cancel.set()
        self._timer.stop()
        if self._thread is not None:
            self._thread.join(wait_s)
