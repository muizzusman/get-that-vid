"""Log viewer, job logs in the queue menu and "Copy diagnostics" (M3.9)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog

from getthatvid.config import Settings
from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.services.applog import JobLogs, MemoryLog
from getthatvid.ui.log_viewer import DIAGNOSTICS_COPIED, LogController
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.settings_dialog import SettingsController, SettingsDialog
from test_ui_queue import add, env, wait_state  # noqa: F401  (env is a fixture)


@pytest.fixture
def clipboard():
    board = QGuiApplication.clipboard()
    saved = board.text()
    yield board
    board.setText(saved)


@pytest.fixture
def memory():
    mem = MemoryLog()
    logger = logging.getLogger("test.viewer")
    logger.handlers[:] = [mem]
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    mem.logger = logger
    return mem


class Row:
    def __init__(self, title, error=None):
        self.title, self.error = title, error


def make(qtbot, memory, jobs=None, rows=None, opened=None):
    window = MainWindow()
    qtbot.addWidget(window)
    ctl = LogController(
        window,
        memory,
        jobs or JobLogs(),
        diagnostics=lambda: "REPORT\n",
        logs_dir=None if opened is None else Path("C:/logs"),
        rows=(rows or {}).get,
        opener=(opened.append if opened is not None else None),
    )
    return window, ctl


def test_app_log_shows_lines_filters_and_refreshes(qtbot, memory, clipboard):
    window, ctl = make(qtbot, memory)
    memory.logger.info("hello there")
    memory.logger.warning("watch out")
    window.shortcuts["log"].activated.emit()
    dlg = ctl.app_dialog
    assert dlg is not None and dlg.isVisible()
    text = dlg.text.toPlainText()
    assert "hello there" in text and "watch out" in text

    dlg.level_combo.setCurrentIndex(1)  # warnings and errors
    assert "hello there" not in dlg.text.toPlainText()
    dlg.level_combo.setCurrentIndex(0)
    dlg.find_edit.setText("WATCH")
    assert dlg.text.toPlainText().endswith("watch out")
    dlg.find_edit.setText("nothing like this")
    assert dlg.text.toPlainText() == "No lines match."
    assert not dlg.copy_button.isEnabled()
    dlg.find_edit.clear()

    memory.logger.error("later")
    qtbot.waitUntil(lambda: "later" in dlg.text.toPlainText(), timeout=3000)
    dlg.copy()
    assert clipboard.text().strip().endswith("later")
    assert ctl.show_app_log() is dlg  # one app log window


def test_empty_log_and_open_folder(qtbot, memory):
    opened = []
    _window, ctl = make(qtbot, memory, opened=opened)
    dlg = ctl.show_app_log()
    assert dlg.text.toPlainText() == "Nothing has been logged yet."
    assert dlg.folder_button is not None
    dlg.folder_button.click()
    assert [p.name for p in opened] == ["logs"]


def test_job_log_and_saved_error(qtbot, memory):
    jobs = JobLogs()
    error = ErrorInfo.from_dict({"code": ErrorCode.UNKNOWN.value, "detail": "Traceback xyz"})
    rows = {1: Row("First video"), 2: Row("Old failure", error)}
    _window, ctl = make(qtbot, memory, jobs=jobs, rows=rows)
    jobs.on_event(1, "state", {"state": "running", "error": None})
    jobs.on_event(1, "log", {"level": "warning", "message": "Some formats are missing"})
    dlg = ctl.show_job_log(1)
    assert dlg.windowTitle() == "Log: First video"
    assert "Some formats are missing" in dlg.text.toPlainText()
    jobs.on_event(1, "state", {"state": "done", "error": None})
    qtbot.waitUntil(lambda: "Finished" in dlg.text.toPlainText(), timeout=3000)
    assert ctl.show_job_log(1) is dlg

    old = ctl.show_job_log(2)  # nothing this session: the error saved with the job
    text = old.text.toPlainText()
    assert error.title in text and "Traceback xyz" in text

    ctl.forget([1])
    assert 1 not in ctl.job_dialogs and not jobs.has(1)


def test_copy_diagnostics(qtbot, memory, clipboard):
    window, ctl = make(qtbot, memory)
    dlg = ctl.show_app_log()
    dlg.diagnostics_button.click()
    assert clipboard.text() == "REPORT\n"
    assert dlg.status.text() == "Diagnostics copied"
    assert window.statusBar().currentMessage() == DIAGNOSTICS_COPIED


def test_queue_menu_has_show_log(qtbot, env):  # noqa: F811
    shown = []
    env.ctl.show_log = shown.append
    env.scheduler.pause_all()
    a, b = add(env, 1, 2)
    qtbot.waitUntil(lambda: len(env.model.rows) == 2, timeout=5000)
    one = {act.text(): act for act in env.ctl.build_menu([a]).actions() if act.text()}
    one["Show log"].trigger()
    assert shown == [a]
    two = {act.text(): act for act in env.ctl.build_menu([a, b]).actions() if act.text()}
    assert not two["Show log"].isEnabled()
    env.ctl.show_log = None
    assert "Show log" not in {act.text() for act in env.ctl.build_menu([a]).actions()}


def test_settings_advanced_has_log_buttons(qtbot, memory, clipboard):
    shown, copied = [], []
    d = SettingsDialog(Settings(), show_log=shown.append, copy_diagnostics=lambda: copied.append(1))
    qtbot.addWidget(d)
    d.view_log_button.click()
    assert shown == [d]  # opened over the modal dialog, so it isn't blocked
    d.diagnostics_button.click()
    assert copied == [1] and d.diagnostics_button.text() == "Diagnostics copied"
    plain = SettingsDialog(Settings())
    qtbot.addWidget(plain)
    assert plain.view_log_button is None and plain.diagnostics_button is None

    # From Settings, the app log is its own window parented to the dialog.
    _window, ctl = make(qtbot, memory)
    over = ctl.show_app_log(d)
    assert over.parentWidget() is d and over is not ctl.app_dialog
    assert over.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    over.close()


def test_settings_controller_passes_dialog_extras(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    seen = {}

    class Fake:
        def __init__(self, settings, parent, **kw):
            seen.update(kw)

        def exec(self):
            return QDialog.DialogCode.Rejected

    ctl = SettingsController(window, Settings(), lambda s: True, make_dialog=Fake,
                             dialog_kw={"show_log": print})  # fmt: skip
    ctl.open("Advanced")
    assert seen == {"start_tab": "Advanced", "show_log": print}
