"""Qt's own messages reach the app log (M5.1)."""

from __future__ import annotations

import logging

import pytest
from PySide6.QtCore import qInstallMessageHandler, qWarning

from getthatvid.services.applog import setup_logging
from getthatvid.ui.qt_log import install_qt_log


@pytest.fixture
def app_logger():
    root = logging.getLogger("getthatvid")
    saved = (list(root.handlers), root.level, root.propagate)
    yield root
    for h in list(root.handlers):
        if getattr(h, "_getthatvid", False):
            root.removeHandler(h)
            h.close()
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])
    root.propagate = saved[2]


@pytest.mark.no_qt_log
def test_qt_warnings_go_to_the_app_log(app_logger, qapp):
    mem = setup_logging(None, "INFO")
    previous = install_qt_log()
    try:
        qWarning("QPainter::begin: Paint device returned engine == 0")
    finally:
        qInstallMessageHandler(previous)
    line = mem.lines()[-1]
    assert "WARNING getthatvid.qt: QPainter::begin" in line
