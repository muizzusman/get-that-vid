"""Look up a video in the background (sweep_01.md M3.2).

``VideoFetcher.fetch(url)`` probes on a thread pool and answers with
``fetched(token, info, options)`` or ``failed(token, error_info)`` on the UI
thread. Each fetch gets a new token and only the newest one is answered, so
pasting a second link while the first is loading never shows the first (F02).
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from typing import Any, Protocol

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from getthatvid.core.errors import ErrorInfo, classify
from getthatvid.core.models import PlaylistEntry, PlaylistHeader, VideoInfo
from getthatvid.core.options import VideoOptions, build_options
from getthatvid.core.probe import ProbeCancelled
from getthatvid.core.urls import YouTubeUrl

log = logging.getLogger(__name__)

Probe = Callable[[YouTubeUrl], VideoInfo]


def _explain(exc: BaseException) -> ErrorInfo:
    """The plain-language error, with the traceback as its detail (for the log
    and crash reports)."""
    return classify(exc, detail="".join(traceback.format_exception(exc))[-4000:])


class _Job(QRunnable):
    def __init__(self, fetcher: VideoFetcher, url: YouTubeUrl, token: int) -> None:
        super().__init__()
        self._fetcher, self._url, self._token = fetcher, url, token

    def run(self) -> None:
        try:
            info = self._fetcher.probe(self._url)
            options = build_options(info)
        except Exception as exc:  # every failure becomes a plain-language error
            log.info("Fetching %s failed: %s", self._url.canonical_url, exc)
            self._fetcher._done.emit(self._token, None, None, _explain(exc))
            return
        self._fetcher._done.emit(self._token, info, options, None)


class VideoFetcher(QObject):
    fetched = Signal(int, object, object)  # token, VideoInfo, VideoOptions
    failed = Signal(int, object)  # token, ErrorInfo
    _done = Signal(int, object, object, object)  # from the pool thread

    def __init__(self, probe: Probe, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.probe = probe
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._token = 0
        self._done.connect(self._deliver)

    @property
    def token(self) -> int:
        return self._token

    def fetch(self, url: YouTubeUrl) -> int:
        self._token += 1
        self._pool.start(_Job(self, url, self._token))
        return self._token

    def cancel(self) -> None:
        """Forget the running fetch (its result will be dropped)."""
        self._token += 1

    def wait(self, ms: int = 30_000) -> bool:
        return self._pool.waitForDone(ms)

    def _deliver(self, token: int, info: Any, options: Any, error: ErrorInfo | None) -> None:
        if token != self._token:
            return  # an older link's answer
        if error is not None:
            self.failed.emit(token, error)
        else:
            assert isinstance(info, VideoInfo) and isinstance(options, VideoOptions)
            self.fetched.emit(token, info, options)


def default_probe(base_opts: Callable[[], dict[str, Any]]) -> Probe:
    """*base_opts* is called for each lookup, so changed settings (cookies) apply at once."""
    from getthatvid.core.probe import probe_video

    return lambda url: probe_video(url, base_opts())


# --- playlists and channels (M3.4) ----------------------------------------------------

BATCH_SIZE = 25
BATCH_SECONDS = 0.25


class _Listing(Protocol):
    header: PlaylistHeader

    def __iter__(self) -> Iterator[PlaylistEntry]: ...
    def __enter__(self) -> _Listing: ...
    def __exit__(self, *exc: object) -> None: ...


Lister = Callable[[YouTubeUrl, threading.Event], _Listing]


class _ListJob(QRunnable):
    def __init__(
        self, fetcher: PlaylistFetcher, url: YouTubeUrl, token: int, cancel: threading.Event
    ) -> None:
        super().__init__()
        self._fetcher, self._url, self._token, self._cancel = fetcher, url, token, cancel

    def run(self) -> None:
        f, token = self._fetcher, self._token
        try:
            with f.lister(self._url, self._cancel) as listing:
                f._header.emit(token, listing.header)
                batch: list[PlaylistEntry] = []
                last = time.monotonic()
                for entry in listing:
                    batch.append(entry)
                    if len(batch) >= BATCH_SIZE or time.monotonic() - last >= BATCH_SECONDS:
                        f._entries.emit(token, batch)
                        batch, last = [], time.monotonic()
                    if self._cancel.is_set():
                        return
                if batch:
                    f._entries.emit(token, batch)
        except ProbeCancelled:
            return
        except Exception as exc:
            log.info("Listing %s failed: %s", self._url.canonical_url, exc)
            f._failed.emit(token, _explain(exc))
            return
        f._finished.emit(token)


class PlaylistFetcher(QObject):
    """Lists a playlist or channel tab in the background, a batch at a time.

    ``start(url)`` -> ``header_ready(token, PlaylistHeader)``, then
    ``entries_found(token, [PlaylistEntry, ...])`` as pages arrive, then
    ``finished(token)`` or ``failed(token, ErrorInfo)``. Only the newest
    listing is answered; ``cancel()`` stops it.
    """

    header_ready = Signal(int, object)
    entries_found = Signal(int, list)
    finished = Signal(int)
    failed = Signal(int, object)
    _header = Signal(int, object)
    _entries = Signal(int, list)
    _finished = Signal(int)
    _failed = Signal(int, object)

    def __init__(self, lister: Lister, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.lister = lister
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._token = 0
        self._cancel = threading.Event()
        # Bound slots, not lambdas: a lambda holding self makes a reference
        # cycle PySide can crash on when it's collected.
        self._header.connect(self._on_header)
        self._entries.connect(self._on_entries)
        self._finished.connect(self._on_finished)
        self._failed.connect(self._on_failed)

    @property
    def token(self) -> int:
        return self._token

    def start(self, url: YouTubeUrl) -> int:
        self.cancel()
        self._cancel = threading.Event()
        self._pool.start(_ListJob(self, url, self._token, self._cancel))
        return self._token

    def cancel(self) -> None:
        self._cancel.set()
        self._token += 1

    def wait(self, ms: int = 30_000) -> bool:
        return self._pool.waitForDone(ms)

    def _on_header(self, token: int, header: PlaylistHeader) -> None:
        if token == self._token:
            self.header_ready.emit(token, header)

    def _on_entries(self, token: int, entries: list[PlaylistEntry]) -> None:
        if token == self._token:
            self.entries_found.emit(token, entries)

    def _on_finished(self, token: int) -> None:
        if token == self._token:
            self.finished.emit(token)

    def _on_failed(self, token: int, error: ErrorInfo) -> None:
        if token == self._token:
            self.failed.emit(token, error)


def default_lister(base_opts: Callable[[], dict[str, Any]]) -> Lister:
    from getthatvid.core.picker import listing_limit
    from getthatvid.core.probe import list_playlist

    return lambda url, cancel: list_playlist(
        url, base_opts(), cancel=cancel, limit=listing_limit(url.playlist_id)
    )


# --- several dropped links (M3.8) -------------------------------------------------------

LinkProbe = Callable[[YouTubeUrl], VideoInfo]


class LinkListing:
    """Looks up each video link in turn and yields it as a ``PlaylistEntry``, so
    the playlist picker can show them. A link that can't be looked up becomes a
    greyed-out row saying why."""

    def __init__(self, urls: list[YouTubeUrl], probe: LinkProbe, cancel: threading.Event) -> None:
        self.header = PlaylistHeader(id="", title="", url="", count=len(urls))
        self._urls, self._probe, self._cancel = urls, probe, cancel

    def __enter__(self) -> LinkListing:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def __iter__(self) -> Iterator[PlaylistEntry]:
        for i, url in enumerate(self._urls, start=1):
            if self._cancel.is_set():
                return
            try:
                info = self._probe(url)
            except ProbeCancelled:
                return
            except Exception as exc:
                yield PlaylistEntry(
                    index=i,
                    id=url.video_id or "",
                    title=url.canonical_url,
                    url=url.canonical_url,
                    problem=classify(exc).title,
                )
                continue
            yield PlaylistEntry(
                index=i,
                id=info.id,
                title=info.title,
                url=info.webpage_url or url.canonical_url,
                duration=info.duration,
                channel=info.channel,
                live_status=info.live_status,
                availability=info.availability,
                is_short=info.is_short,
            )


def links_lister(probe: LinkProbe, urls: list[YouTubeUrl]) -> Lister:
    """A ``Lister`` for ``PlaylistFetcher`` that looks up *urls* (the url it's
    started with is ignored)."""
    return lambda _url, cancel: LinkListing(urls, probe, cancel)
