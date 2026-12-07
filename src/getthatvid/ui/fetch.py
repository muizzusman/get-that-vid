"""Look up a video in the background (sweep_01.md M3.2).

``VideoFetcher.fetch(url)`` probes on a thread pool and answers with
``fetched(token, info, options)`` or ``failed(token, error_info)`` on the UI
thread. Each fetch gets a new token and only the newest one is answered, so
pasting a second link while the first is loading never shows the first (F02).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from getthatvid.core.errors import ErrorInfo, classify
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import VideoOptions, build_options
from getthatvid.core.urls import YouTubeUrl

log = logging.getLogger(__name__)

Probe = Callable[[YouTubeUrl], VideoInfo]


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
            self._fetcher._done.emit(self._token, None, None, classify(exc))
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


def default_probe(base_opts: dict[str, Any]) -> Probe:
    from getthatvid.core.probe import probe_video

    return lambda url: probe_video(url, base_opts)
