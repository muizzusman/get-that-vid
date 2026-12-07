"""Connects the main window to the app's services.

* M3.2: a submitted link is looked up in the background and shown on the
  preview card.
* M3.3: the fetched video fills the Simple/Advanced options; Download hands a
  JobSpec built from **that video** to ``enqueue`` (the scheduler in the app).
  Editing the link afterwards clears the options, so they can never be
  applied to a different video than the one shown (F02).

Later milestones add the playlist picker (M3.4) and the queue view (M3.5).
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject

from getthatvid.core.errors import ErrorInfo
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import VideoOptions
from getthatvid.core.urls import UrlKind, YouTubeUrl, parse_youtube_url
from getthatvid.ui.fetch import VideoFetcher
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.options_panel import OptionsPanel

Enqueue = Callable[[JobSpec], None]


class MainController(QObject):
    def __init__(
        self, window: MainWindow, fetcher: VideoFetcher, enqueue: Enqueue | None = None
    ) -> None:
        super().__init__(window)
        self.window = window
        self.fetcher = fetcher
        self.enqueue = enqueue
        self.info: VideoInfo | None = None
        self.options: VideoOptions | None = None
        self.panel = OptionsPanel(lambda: window.mode, self)
        window.set_options_widgets(self.panel.simple, self.panel.advanced, self.panel.footer)
        window.mode_group.idClicked.connect(self.panel.mode_changed)
        window.url_submitted.connect(self.open)
        window.url_bar.textEdited.connect(self._url_edited)
        fetcher.fetched.connect(self._fetched)
        fetcher.failed.connect(self._failed)
        self.panel.download_requested.connect(self._download)

    def open(self, url: YouTubeUrl) -> None:
        self.info = self.options = None
        self.panel.clear()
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
        self.panel.set_video(info, options)
        self.window.statusBar().clearMessage()

    def _failed(self, _token: int, error: ErrorInfo) -> None:
        self.window.preview.show_error(error.title, error.explanation)
        self.window.statusBar().showMessage(error.message, 10_000)

    def _url_edited(self, text: str) -> None:
        """The link changed after a fetch: the options belong to the old video."""
        if self.info is None:
            return
        try:
            same = parse_youtube_url(text).video_id == self.info.id
        except ValueError:
            same = False
        if not same:
            self.info = self.options = None
            self.panel.clear()

    def _download(self, spec: JobSpec) -> None:
        if self.enqueue is None:
            return
        try:
            self.enqueue(spec)
        except Exception as exc:  # e.g. the queue database can't be written
            self.window.statusBar().showMessage(f"Couldn't add the download: {exc}", 10_000)
            return
        self.window.statusBar().showMessage(f"Added to the queue: {spec.title}", 6_000)
