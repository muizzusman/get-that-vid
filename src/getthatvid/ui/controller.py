"""Connects the main window to the app's services.

* M3.2: a submitted link is looked up in the background and shown on the
  preview card.
* M3.3: the fetched video fills the Simple/Advanced options; Download hands a
  JobSpec built from **that video** to ``enqueue`` (the scheduler in the app).
  Editing the link afterwards clears the options, so they can never be
  applied to a different video than the one shown (F02).

* M3.4: a playlist or channel link opens the picker, which fills in while
  the listing arrives; each picked video is queued as its own job (D3).

The queue view comes in M3.5.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject

from getthatvid.core.errors import ErrorInfo
from getthatvid.core.filenames import DEFAULT_TEMPLATE
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import VideoOptions
from getthatvid.core.picker import listing_limit
from getthatvid.core.urls import UrlKind, YouTubeUrl, parse_youtube_url
from getthatvid.ui.fetch import LinkProbe, PlaylistFetcher, VideoFetcher, links_lister
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.options_panel import OptionsPanel
from getthatvid.ui.playlist_picker import PlaylistPicker

Enqueue = Callable[[JobSpec], None]


class MainController(QObject):
    def __init__(
        self,
        window: MainWindow,
        fetcher: VideoFetcher,
        enqueue: Enqueue | None = None,
        *,
        lister: PlaylistFetcher | None = None,
        filename_template: Callable[[], str] = lambda: DEFAULT_TEMPLATE,
        link_probe: LinkProbe | None = None,
        download_dir: Callable[[], Path] | None = None,
    ) -> None:
        super().__init__(window)
        self.window = window
        self.fetcher = fetcher
        self.enqueue = enqueue
        self.lister = lister
        self.filename_template = filename_template
        self.picker: PlaylistPicker | None = None
        self.info: VideoInfo | None = None
        self.options: VideoOptions | None = None
        self.panel = OptionsPanel(lambda: window.mode, self, download_dir=download_dir)
        window.set_options_widgets(self.panel.simple, self.panel.advanced, self.panel.footer)
        window.mode_group.idClicked.connect(self.panel.mode_changed)
        window.url_submitted.connect(self.open)
        window.url_bar.textEdited.connect(self._url_edited)
        fetcher.fetched.connect(self._fetched)
        fetcher.failed.connect(self._failed)
        self.panel.download_requested.connect(self._download)
        # Several dropped links are looked up one by one into the same picker (M3.8).
        self.link_probe = link_probe
        self.links = PlaylistFetcher(links_lister(link_probe, []), self) if link_probe else None
        window.links_dropped.connect(self.open_links)
        for f in (lister, self.links):
            if f is not None:
                f.header_ready.connect(self._list_header)
                f.entries_found.connect(self._list_entries)
                f.finished.connect(self._list_finished)
                f.failed.connect(self._list_failed)

    def open(self, url: YouTubeUrl) -> None:
        self.info = self.options = None
        self.panel.clear()
        if url.kind is not UrlKind.VIDEO:
            self.fetcher.cancel()
            self.open_list(url)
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
        if self._enqueue_all([spec]):
            self.window.statusBar().showMessage(f"Added to the queue: {spec.title}", 6_000)

    def _enqueue_all(self, specs: list[JobSpec]) -> bool:
        if self.enqueue is None:
            return False
        try:
            for spec in specs:
                self.enqueue(spec)
        except Exception as exc:  # e.g. the queue database can't be written
            self.window.statusBar().showMessage(f"Couldn't add the download: {exc}", 10_000)
            return False
        return True

    # --- playlists and channels (M3.4) -------------------------------------------------

    def open_list(self, url: YouTubeUrl) -> None:
        what = "playlist" if url.kind is UrlKind.PLAYLIST else "channel"
        if self.lister is None:
            self.window.preview.show_notice(
                f"This is a {what} link", f"Choosing videos from a {what} isn't available here."
            )
            return
        self._close_picker()
        self.window.preview.show_notice(
            f"This is a {what} link", "Choose the videos you want in the window that opened."
        )
        picker = PlaylistPicker(
            what,
            base_template=self.filename_template(),
            limit=listing_limit(url.playlist_id),
            parent=self.window,
        )
        picker.accepted.connect(self._picked)
        picker.finished.connect(self._picker_closed)
        self.picker = picker
        self.lister.start(url)
        picker.open()

    def open_links(self, urls: list[YouTubeUrl]) -> None:
        """Links dropped on the window or found in a dropped .txt file. One link
        opens like a pasted one; several videos open in the picker."""
        if not urls:
            return
        if len(urls) == 1:
            self.window.open_url(urls[0].canonical_url)
            return
        videos = [u for u in urls if u.kind is UrlKind.VIDEO]
        lists = len(urls) - len(videos)
        if not videos or self.links is None or self.link_probe is None:
            self.window.open_url(urls[0].canonical_url)
            if len(urls) > 1:
                self.window.statusBar().showMessage(
                    "Opened the first link. Drop the others one at a time.", 10_000
                )
            return
        self._close_picker()
        self.links.lister = links_lister(self.link_probe, videos)
        picker = PlaylistPicker("links", base_template=self.filename_template(), parent=self.window)
        picker.accepted.connect(self._picked)
        picker.finished.connect(self._picker_closed)
        self.picker = picker
        self.links.start(videos[0])
        picker.open()
        if lists:
            self.window.statusBar().showMessage(
                f"Skipped {lists} playlist or channel link{'s' if lists != 1 else ''}; "
                "drop those one at a time.",
                10_000,
            )

    def _list_header(self, _token: int, header: object) -> None:
        if self.picker is not None:
            self.picker.set_header(header)  # type: ignore[arg-type]

    def _list_entries(self, _token: int, entries: list) -> None:
        if self.picker is not None:
            self.picker.add_entries(entries)

    def _list_finished(self, _token: int) -> None:
        if self.picker is not None:
            self.picker.set_finished()

    def _list_failed(self, _token: int, error: ErrorInfo) -> None:
        if self.picker is not None:
            self.picker.set_error(error)

    def _picked(self) -> None:
        picker = self.sender()
        if not isinstance(picker, PlaylistPicker):
            return
        jobs = picker.jobs()
        if jobs and self._enqueue_all(jobs):
            n = len(jobs)
            videos = f"{n} video{'s' if n != 1 else ''}"
            if picker.kind == "links":
                message = f"Added {videos} to the queue"
            else:
                where = picker.header.title if picker.header else f"the {picker.kind}"
                message = f"Added {videos} from {where} to the queue"
            self.window.statusBar().showMessage(message, 8_000)

    def _picker_closed(self, _result: int) -> None:
        picker = self.sender()
        if picker is self.picker:
            self._close_picker()

    def _close_picker(self) -> None:
        for f in (self.lister, self.links):
            if f is not None:
                f.cancel()  # stop listing; nobody is looking
        if self.picker is not None:
            picker, self.picker = self.picker, None
            if picker.isVisible():
                picker.reject()
            picker.deleteLater()
