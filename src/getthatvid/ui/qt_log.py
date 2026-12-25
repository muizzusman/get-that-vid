"""Qt's own messages into the app log (sweep_01.md M5.1).

Without this, Qt's warnings ("QPainter::begin: ...", font and plugin
problems) go to a console a windowed exe doesn't have, and are lost.
"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler

log = logging.getLogger("getthatvid.qt")

_LEVELS = {
    QtMsgType.QtDebugMsg: logging.DEBUG,
    QtMsgType.QtInfoMsg: logging.INFO,
    QtMsgType.QtWarningMsg: logging.WARNING,
    QtMsgType.QtCriticalMsg: logging.ERROR,
    QtMsgType.QtFatalMsg: logging.CRITICAL,
}


def _handler(kind: QtMsgType, context: QMessageLogContext, message: str) -> None:
    fields: dict[str, Any] = {}
    if context.category and context.category != "default":
        fields["category"] = context.category
    log.log(_LEVELS.get(kind, logging.WARNING), "%s", message, extra={"fields": fields})


def install_qt_log() -> Any:
    """Send Qt's messages to the "getthatvid.qt" logger. Returns the handler
    that was there before, to put back with ``qInstallMessageHandler``."""
    return qInstallMessageHandler(_handler)


__all__ = ["install_qt_log"]
