"""Log viewer and "Copy diagnostics" (sweep_01.md M3.9, F18).

* The app log: Settings > Advanced > "View log", or Ctrl+Shift+L. Everything
  the app logged this session, with a filter for warnings and errors, a find
  box, Copy, and "Open log folder" for the files on disk.
* A job's log: "Show log" in a queue row's menu. What happened to that
  download: started, paused, yt-dlp's warnings and errors, and the full
  error when it failed.
* "Copy diagnostics" puts versions, programs, settings with private data
  hidden and the last 200 log lines on the clipboard, ready to paste into a
  bug report.

Both dialogs aren't modal and refresh while they're open.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QFontDatabase, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from getthatvid import APP_NAME

REFRESH_MS = 1000
LineSource = Callable[[int], list[str]]  # min_level -> lines
LEVELS = (("Everything", logging.NOTSET), ("Warnings and errors", logging.WARNING))
DIAGNOSTICS_COPIED = (
    "Diagnostics copied. Paste them into your bug report. Your user name and folders are "
    "hidden; read it through before sharing if you like."
)


class LogDialog(QDialog):
    def __init__(
        self,
        title: str,
        source: LineSource,
        *,
        counter: Callable[[], int] = lambda: 0,
        empty_text: str = "Nothing has been logged yet.",
        open_folder: Callable[[], None] | None = None,
        copy_diagnostics: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.resize(820, 520)
        self.source = source
        self.counter = counter
        self.empty_text = empty_text
        self._seen: int | None = None

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.level_combo = QComboBox()
        for label, level in LEVELS:
            self.level_combo.addItem(label, level)
        self.level_combo.currentIndexChanged.connect(self.refresh)
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Find in log")
        self.find_edit.setClearButtonEnabled(True)
        self.find_edit.textChanged.connect(self.refresh)
        top.addWidget(QLabel("Show"))
        top.addWidget(self.level_combo)
        top.addStretch(1)
        top.addWidget(self.find_edit, 1)
        lay.addLayout(top)

        self.text = QPlainTextEdit()
        self.text.setObjectName("logText")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        lay.addWidget(self.text, 1)

        self.status = QLabel()
        self.status.setProperty("muted", "true")

        buttons = QHBoxLayout()
        self.copy_button = QPushButton("Copy")
        self.copy_button.setToolTip("Copy the lines shown")
        self.copy_button.clicked.connect(self.copy)
        buttons.addWidget(self.copy_button)
        self.folder_button = None
        if open_folder is not None:
            self.folder_button = QPushButton("Open log folder")
            self.folder_button.clicked.connect(open_folder)
            buttons.addWidget(self.folder_button)
        self.diagnostics_button = None
        if copy_diagnostics is not None:
            self.diagnostics_button = QPushButton("Copy diagnostics")
            self.diagnostics_button.setToolTip(
                "Copy versions, settings (private data hidden) and the last 200 log lines "
                "for a bug report"
            )
            self.diagnostics_button.clicked.connect(
                lambda: (copy_diagnostics(), self.say("Diagnostics copied"))
            )
            buttons.addWidget(self.diagnostics_button)
        buttons.addWidget(self.status, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        lay.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._tick)
        self.refresh()

    # --- content -------------------------------------------------------------------------

    def shown_lines(self) -> list[str]:
        lines = self.source(self.level_combo.currentData() or logging.NOTSET)
        needle = self.find_edit.text().strip().lower()
        if needle:
            lines = [line for line in lines if needle in line.lower()]
        return lines

    def refresh(self) -> None:
        self._seen = self.counter()
        lines = self.shown_lines()
        bar = self.text.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        keep = bar.value()
        if lines:
            self.text.setPlainText("\n".join(lines))
        else:
            filtered = self.find_edit.text().strip() or self.level_combo.currentIndex() > 0
            self.text.setPlainText("No lines match." if filtered else self.empty_text)
        if at_end:
            self.text.moveCursor(QTextCursor.MoveOperation.End)
            self.text.moveCursor(QTextCursor.MoveOperation.StartOfLine)  # no sideways scroll
            bar.setValue(bar.maximum())
        else:
            bar.setValue(keep)
        self.copy_button.setEnabled(bool(lines))

    def _tick(self) -> None:
        if self.counter() != self._seen:
            self.refresh()

    def copy(self) -> None:
        QGuiApplication.clipboard().setText("\n".join(self.shown_lines()) + "\n")
        self.say("Copied")

    def say(self, message: str) -> None:
        self.status.setText(message)
        self.status.setToolTip(message)

    def showEvent(self, event: Any) -> None:
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event: Any) -> None:
        self._timer.stop()
        super().hideEvent(event)


class LogController(QObject):
    """Opens the app log and job logs, and copies diagnostics."""

    def __init__(
        self,
        window: Any,
        memory: Any,  # applog.MemoryLog
        jobs: Any,  # applog.JobLogs
        *,
        diagnostics: Callable[[], str],
        logs_dir: Path | None = None,
        rows: Callable[[int], Any] = lambda _jid: None,  # job id -> QueueRow
        opener: Callable[[Path], None] | None = None,
    ) -> None:
        super().__init__(window)
        from getthatvid.services.history import open_with_default_app

        self.window = window
        self.memory = memory
        self.jobs = jobs
        self.diagnostics = diagnostics
        self.logs_dir = logs_dir
        self.rows = rows
        self.opener = opener or open_with_default_app
        self.app_dialog: LogDialog | None = None
        self.job_dialogs: dict[int, LogDialog] = {}
        window.log_requested.connect(self.show_app_log)

    def show_app_log(self, parent: QWidget | None = None) -> LogDialog:
        """The app log. From a modal dialog (Settings) pass it as *parent*, so
        the log isn't blocked by it; that copy closes with its parent."""
        if parent is not None and parent is not self.window:
            dlg = self._app_log_dialog(parent)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            return self._present(dlg)
        if self.app_dialog is None:
            self.app_dialog = self._app_log_dialog(self.window)
        return self._present(self.app_dialog)

    def _app_log_dialog(self, parent: QWidget) -> LogDialog:
        return LogDialog(
            f"{APP_NAME} log",
            lambda level: self.memory.lines(min_level=level),
            counter=lambda: self.memory.count,
            open_folder=self.open_folder if self.logs_dir is not None else None,
            copy_diagnostics=self.copy_diagnostics,
            parent=parent,
        )

    def show_job_log(self, job_id: int) -> LogDialog:
        dlg = self.job_dialogs.get(job_id)
        if dlg is None:
            row = self.rows(job_id)
            title = getattr(row, "title", "") or f"Download {job_id}"
            dlg = LogDialog(
                f"Log: {title}",
                lambda level: self._job_lines(job_id, level),
                counter=lambda: self.jobs.count,
                empty_text="Nothing has happened to this download yet in this session.",
                copy_diagnostics=self.copy_diagnostics,
                parent=self.window,
            )
            self.job_dialogs[job_id] = dlg
        return self._present(dlg)

    def _job_lines(self, job_id: int, level: int) -> list[str]:
        lines = self.jobs.lines(job_id, level)
        if lines:
            return lines
        # Nothing this session (e.g. it failed before the app restarted): the saved error.
        row = self.rows(job_id)
        error = getattr(row, "error", None)
        if error is None:
            return []
        out = [f"ERROR   {error.title}", f"        {error.explanation}"]
        for extra in (error.message, error.detail):
            if extra and extra not in out:
                out.append(extra)
        return out

    def _present(self, dlg: LogDialog) -> LogDialog:
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def forget(self, job_ids: list[int]) -> None:
        """Rows were removed from the queue: drop their logs and dialogs."""
        self.jobs.forget(job_ids)
        for jid in job_ids:
            dlg = self.job_dialogs.pop(jid, None)
            if dlg is not None:
                dlg.close()
                dlg.deleteLater()

    def open_folder(self) -> None:
        if self.logs_dir is None:
            return
        try:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            self.opener(self.logs_dir)
        except OSError as exc:
            logging.getLogger(__name__).warning("Can't open the log folder: %s", exc)

    def copy_diagnostics(self) -> str:
        QGuiApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:  # asks ffmpeg and Deno for their versions: a moment
            text = self.diagnostics()
        finally:
            QGuiApplication.restoreOverrideCursor()
        QGuiApplication.clipboard().setText(text)
        self.window.statusBar().showMessage(DIAGNOSTICS_COPIED, 8000)
        return text


__all__ = ["DIAGNOSTICS_COPIED", "LogController", "LogDialog"]
