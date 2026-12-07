"""Connects the main window to the app's services.

M3.2: a submitted link is looked up in the background and shown on the
preview card. Later milestones add the options (M3.3), the playlist picker
(M3.4) and the queue (M3.5) here.
"""

from __future__ import annotations

from PySide6.QtCore import QObject

from getthatvid.core.errors import ErrorInfo
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import VideoOptions
from getthatvid.core.urls import UrlKind, YouTubeUrl
from getthatvid.ui.fetch import VideoFetcher
from getthatvid.ui.main_window import MainWindow


class MainController(QObject):
    def __init__(self, window: MainWindow, fetcher: VideoFetcher) -> None:
        super().__init__(window)
        self.window = window
        self.fetcher = fetcher
        self.info: VideoInfo | None = None
        self.options: VideoOptions | None = None
        window.url_submitted.connect(self.open)
        fetcher.fetched.connect(self._fetched)
        fetcher.failed.connect(self._failed)

    def open(self, url: YouTubeUrl) -> None:
        self.info = self.options = None
        if url.kind is not UrlKind.VIDEO:
            self.fetcher.cancel()
            what = "playlist" if url.kind is UrlKind.PLAYLIST else "channel"
            self.window.preview.show_notice(
                f"This is a {what} link",
                f"Choosing videos from a {what} isn't available yet. "
                "Paste a link to a single video for now.",
            )
            return
        self.window.preview.show_loading(url.canonical_url)
        self.window.statusBar().showMessage("Looking up the video…")
        self.fetcher.fetch(url)

    def _fetched(self, _token: int, info: VideoInfo, options: VideoOptions) -> None:
        self.info, self.options = info, options
        self.window.preview.show_video(info, options)
        self.window.statusBar().clearMessage()

    def _failed(self, _token: int, error: ErrorInfo) -> None:
        self.window.preview.show_error(error.title, error.explanation)
        self.window.statusBar().showMessage(error.message, 10_000)
