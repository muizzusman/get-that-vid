"""Clipboard watching and the "Add?" toast (sweep_01.md M3.8, D10).

When "Offer to add YouTube links I copy" is on, copying a YouTube link
anywhere shows a small toast in the corner of the window: what was copied,
with Add and a close button. It goes away by itself after a few seconds and
never adds anything without a click. While the window is hidden or in the
background, the tray shows a notification instead; clicking it adds the link.

The same link isn't offered twice in a row, and a link that's already in the
URL bar isn't offered at all.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QClipboard, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from getthatvid.core.urls import UrlKind, YouTubeUrl, find_youtube_urls, parse_youtube_url

TOAST_MS = 10_000
KIND_TEXT = {
    UrlKind.VIDEO: "You copied a YouTube video link",
    UrlKind.PLAYLIST: "You copied a YouTube playlist link",
    UrlKind.CHANNEL: "You copied a YouTube channel link",
}


class ClipboardWatcher(QObject):
    """Emits ``link_copied(YouTubeUrl)`` for a newly copied YouTube link."""

    link_copied = Signal(object)

    def __init__(
        self,
        clipboard: QClipboard,
        enabled: Callable[[], bool],
        *,
        current_url: Callable[[], str] = lambda: "",
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.clipboard = clipboard
        self.enabled = enabled
        self.current_url = current_url
        self.last: str | None = None
        clipboard.dataChanged.connect(self.check)

    def check(self) -> YouTubeUrl | None:
        if not self.enabled() or self.clipboard.ownsClipboard():
            return None  # off, or the app copied it itself (Copy link in the queue)
        found = find_youtube_urls(self.clipboard.text(), limit=1)
        if not found:
            return None
        url = found[0]
        key = url.canonical_url
        if key == self.last:
            return None
        self.last = key
        try:
            if parse_youtube_url(self.current_url()).canonical_url == key:
                return None  # it's already in the URL bar
        except ValueError:
            pass
        self.link_copied.emit(url)
        return url


class LinkToast(QFrame):
    """The "Add?" toast, kept in the bottom-right corner of *host*."""

    add_requested = Signal(object)  # YouTubeUrl

    def __init__(self, host: QWidget, *, timeout_ms: int = TOAST_MS) -> None:
        super().__init__(host)
        self.setObjectName("linkToast")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.url: YouTubeUrl | None = None
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 8, 10)
        row.setSpacing(10)
        self.text = QLabel()
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.link = QLabel()
        self.link.setProperty("muted", "true")
        col = QWidget()
        cl = QVBoxLayout(col)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(2)
        cl.addWidget(self.text)
        cl.addWidget(self.link)
        row.addWidget(col, 1)
        self.add_button = QPushButton("Add")
        self.add_button.setProperty("role", "primary")
        self.add_button.clicked.connect(self._add)
        self.close_button = QToolButton()
        self.close_button.setText("✕")
        self.close_button.setToolTip("Dismiss")
        self.close_button.setAutoRaise(True)
        self.close_button.clicked.connect(self.hide)
        row.addWidget(self.add_button)
        row.addWidget(self.close_button)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(timeout_ms)
        self._timer.timeout.connect(self._expire)
        self.hide()
        host.installEventFilter(self)

    def show_link(self, url: YouTubeUrl) -> None:
        self.url = url
        self.text.setText(KIND_TEXT[url.kind])
        fm = QFontMetrics(self.link.font())
        self.link.setText(fm.elidedText(url.canonical_url, Qt.TextElideMode.ElideMiddle, 300))
        self.link.setToolTip(url.canonical_url)
        self.adjustSize()
        self._place()
        self.show()
        self.raise_()
        self._timer.start()

    def _add(self) -> None:
        self.hide()
        if self.url is not None:
            self.add_requested.emit(self.url)

    def _expire(self) -> None:
        if self.underMouse():  # don't vanish while the pointer is on it
            self._timer.start()
        else:
            self.hide()

    def _place(self) -> None:
        host = self.parentWidget()
        if host is None:
            return
        margin = 16
        bottom = host.height() - margin
        bar = getattr(host, "statusBar", None)
        if callable(bar):
            bottom -= bar().height()
        self.move(host.width() - self.width() - margin, bottom - self.height())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._place()
        return False


__all__ = ["ClipboardWatcher", "LinkToast"]
