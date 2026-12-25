"""Tray icon and Windows notifications (sweep_01.md M3.8, D19).

* ``Tray``: the icon in the notification area, with a menu (Open, Paste link,
  Pause all, Resume all, Quit) and a tooltip like "Get That Vid · 2
  downloading · 3 queued". Clicking it brings the window back. With "Keep
  running in the tray" on, closing the window hides it there instead of
  quitting; the first time, a notification says so.
* ``DownloadNotifier``: a notification when downloads finish or fail while
  the window isn't the active one. Several finishing close together are
  combined into one. Clicking the notification is the "Open" action: it opens
  the file (one finished download) or brings the window back.

Qt's tray messages can't carry buttons, so the click is the action. If
action buttons are wanted later, this is where WinRT toasts would go.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from getthatvid import APP_NAME
from getthatvid.services.store import JobState

ICON = Path(__file__).with_name("assets") / "app-icon.svg"
GROUP_MS = 1500  # downloads finishing this close together share one notification


def app_icon() -> QIcon:
    return QIcon(str(ICON))


class Tray(QObject):
    def __init__(
        self,
        window: Any,
        *,
        quit_app: Callable[[], None],
        pause_all: Callable[[], None] | None = None,
        resume_all: Callable[[], None] | None = None,
        icon: QSystemTrayIcon | None = None,
    ) -> None:
        super().__init__(window)
        self.window = window
        self.quit_app = quit_app
        self.icon = icon or QSystemTrayIcon(app_icon(), self)
        self._on_click: Callable[[], None] | None = None
        self._told_hidden = False

        menu = QMenu()
        self.menu = menu
        self.open_action = self._add("Open " + APP_NAME, self.show_window)
        self.paste_action = self._add("Paste link", self._paste)
        menu.addSeparator()
        self.pause_action = self._add("Pause all", pause_all or (lambda: None))
        self.resume_action = self._add("Resume all", resume_all or (lambda: None))
        menu.addSeparator()
        self.quit_action = self._add("Quit", self.quit)
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(self._activated)
        self.icon.messageClicked.connect(self._message_clicked)
        window.activity_changed.connect(self.set_activity)
        window.hidden_to_tray.connect(self._hidden)
        self.set_activity(0, 0)
        self.icon.show()

    def _add(self, text: str, slot: Callable[[], None]) -> QAction:
        act = self.menu.addAction(text)
        act.triggered.connect(slot)
        return act

    @property
    def available(self) -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    # --- window ------------------------------------------------------------------------

    def show_window(self) -> None:
        self.window.bring_to_front()
        self.window.activateWindow()

    def _paste(self) -> None:
        self.show_window()
        self.window.paste_link()

    def quit(self) -> None:
        self.window.quitting = True
        self.quit_app()

    def _activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_window()

    def _hidden(self) -> None:
        if not self._told_hidden:
            self._told_hidden = True
            self.notify(
                f"{APP_NAME} is still running",
                "Downloads carry on here. Right-click this icon to quit.",
                self.show_window,
            )

    # --- status ------------------------------------------------------------------------

    def set_activity(self, running: int, queued: int) -> None:
        parts = [APP_NAME]
        if running:
            parts.append(f"{running} downloading")
        if queued:
            parts.append(f"{queued} queued")
        self.icon.setToolTip(" · ".join(parts))
        self.pause_action.setEnabled(bool(running or queued))

    def notify(self, title: str, body: str, on_click: Callable[[], None] | None = None) -> None:
        """A Windows notification; *on_click* runs if the user clicks it."""
        self._on_click = on_click
        self.icon.showMessage(title, body, app_icon(), 6000)

    def _message_clicked(self) -> None:
        action, self._on_click = self._on_click, None
        if action is not None:
            action()

    def hide(self) -> None:
        self.icon.hide()


class DownloadNotifier(QObject):
    """Feeds finished and failed downloads from the queue model to the tray."""

    def __init__(
        self,
        tray: Tray,
        model: Any,  # QueueModel: get(job_id) -> QueueRow
        *,
        enabled: Callable[[], bool],
        in_view: Callable[[], bool],
        opener: Callable[[Path], None] | None = None,
        show_queue: Callable[[], None] | None = None,
        group_ms: int = GROUP_MS,
    ) -> None:
        super().__init__(tray)
        from getthatvid.services.history import open_with_default_app

        self.tray = tray
        self.model = model
        self.enabled = enabled
        self.in_view = in_view
        self.opener = opener or open_with_default_app
        self.show_queue = show_queue or tray.show_window
        self.done: list[Any] = []
        self.failed: list[Any] = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(group_ms)
        self._timer.timeout.connect(self.flush)

    def on_event(self, job_id: int, kind: str, data: dict[str, Any]) -> None:
        """Connect after the queue model, so the row is already up to date."""
        if kind != "state" or not self.enabled() or self.in_view():
            return
        state = JobState(data["state"])
        if state not in (JobState.DONE, JobState.FAILED):
            return
        row = self.model.get(job_id)
        if row is None:
            return
        (self.done if state is JobState.DONE else self.failed).append(row)
        self._timer.start()

    def flush(self) -> None:
        self._timer.stop()
        done, failed = self.done, self.failed
        self.done, self.failed = [], []
        if not done and not failed:
            return
        if len(done) == 1 and not failed:
            row = done[0]
            files = [Path(f) for f in row.files[:1]]  # the video, not its subtitles
            self.tray.notify("Download finished", row.title, lambda: self._open(files))
        elif done and not failed:
            self.tray.notify(
                f"{len(done)} downloads finished",
                ", ".join(r.title for r in done[:3]) + ("…" if len(done) > 3 else ""),
                self.show_queue,
            )
        elif len(failed) == 1 and not done:
            row = failed[0]
            why = row.error.title if row.error else "Something went wrong"
            self.tray.notify("Download failed", f"{row.title}: {why}", self.show_queue)
        else:
            parts = []
            if done:
                parts.append(f"{len(done)} finished")
            parts.append(f"{len(failed)} failed")
            self.tray.notify("Downloads", ", ".join(parts), self.show_queue)

    def _open(self, files: list[Path]) -> None:
        existing = [f for f in files if f.exists()]
        if existing:
            try:
                self.opener(existing[0])
                return
            except OSError:
                pass
        self.show_queue()


__all__ = ["DownloadNotifier", "Tray", "app_icon"]
