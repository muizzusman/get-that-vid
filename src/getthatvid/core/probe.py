"""Fetch metadata from YouTube (sweep_01.md M1.3, fixes audit finding F07).

* ``probe_video()``: full metadata and formats for ONE video. Never expands a
  playlist, even if the link carries ``&list=``.
* ``list_playlist()``: a fast *flat* listing of a playlist or channel tab
  (titles, IDs, durations, no formats), returned as an iterable that fetches
  YouTube's pages lazily. The first entries arrive after about one request,
  so the UI can show them while the rest load, and ``cancel`` stops it early.

These calls block; the UI runs them on a worker thread. ``socket_timeout``
bounds every network wait. Pass ``Binaries.ytdlp_options()`` as
``base_opts`` so yt-dlp uses the bundled Deno for YouTube's JS challenges.

No Qt here.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager
from types import TracebackType
from typing import Any

from getthatvid.core import ytdlp_runtime
from getthatvid.core.cookies import CookieFileError, youtube_dl
from getthatvid.core.models import PlaylistEntry, PlaylistHeader, VideoInfo
from getthatvid.core.urls import UrlKind, YouTubeUrl, parse_youtube_url

log = logging.getLogger(__name__)

SOCKET_TIMEOUT_S = 20
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class ProbeError(Exception):
    """Fetching metadata failed. ``str(err)`` is yt-dlp's message, cleaned up;
    M1.10 maps it to a friendly explanation."""


class ProbeCancelled(ProbeError):
    """The caller set the cancel event."""


class _YtDlpLogger:
    """Route yt-dlp's messages into Python logging instead of the console."""

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        log.warning("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        log.error("yt-dlp: %s", msg)


def clean_message(exc: BaseException) -> str:
    text = _ANSI_RE.sub("", str(exc)).strip()
    return text.removeprefix("ERROR: ").strip() or type(exc).__name__


def build_opts(base_opts: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,  # warnings go to our logger
        "noprogress": True,
        "skip_download": True,
        "socket_timeout": SOCKET_TIMEOUT_S,
        "logger": _YtDlpLogger(),
    }
    opts.update(base_opts or {})
    opts.update(overrides)
    return opts


def _ytdlp_errors() -> tuple[type[Exception], ...]:
    """Asked for when an error arrives, not at import: an update replaces yt-dlp (M7.1)."""
    from yt_dlp.utils import DownloadError, ExtractorError

    return DownloadError, ExtractorError


def _as_url(url: YouTubeUrl | str) -> YouTubeUrl:
    return url if isinstance(url, YouTubeUrl) else parse_youtube_url(url)


# --------------------------------------------------------------------------- #
#  Single video
# --------------------------------------------------------------------------- #


def _not_started(exc: BaseException) -> bool:
    from getthatvid.core.errors import ErrorCode, classify

    return classify(exc).code is ErrorCode.LIVE_NOT_STARTED


def _upcoming_info(
    url: str, base_opts: dict[str, Any] | None, original: BaseException
) -> dict[str, Any]:
    """The details of a stream or premiere that hasn't started (title, start time,
    no formats yet). YouTube's "not started" answer is only turned off here, once
    we know that's the reason: the same switch would hide real errors."""
    opts = build_opts(base_opts, noplaylist=True, ignore_no_formats_error=True)
    try:
        with youtube_dl(opts) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except (*_ytdlp_errors(), CookieFileError):
        raise ProbeError(clean_message(original)) from original
    if not isinstance(info, dict) or info.get("live_status") != "is_upcoming":
        raise ProbeError(clean_message(original)) from original
    return info


def probe_video(url: YouTubeUrl | str, base_opts: dict[str, Any] | None = None) -> VideoInfo:
    """Full metadata (including formats) for one video."""
    parsed = _as_url(url)
    if parsed.kind is not UrlKind.VIDEO:
        raise ValueError(f"probe_video needs a video link, got a {parsed.kind} link")
    source_url = parsed.canonical_url

    with ytdlp_runtime.in_use():
        try:
            with youtube_dl(build_opts(base_opts, noplaylist=True)) as ydl:
                info = ydl.extract_info(source_url, download=False)
        except _ytdlp_errors() as exc:
            if not _not_started(exc):
                raise ProbeError(clean_message(exc)) from exc
            info = _upcoming_info(source_url, base_opts, exc)
        except CookieFileError as exc:
            raise ProbeError(clean_message(exc)) from exc

    if not isinstance(info, dict) or info.get("_type") == "playlist" or not info.get("id"):
        raise ProbeError("YouTube returned something other than a single video")
    return VideoInfo.from_info(info, source_url, is_short_hint=parsed.is_short)


# --------------------------------------------------------------------------- #
#  Playlists and channel tabs
# --------------------------------------------------------------------------- #


class PlaylistListing:
    """A lazily fetched flat listing. Use as a context manager::

    with list_playlist(url) as listing:
        show(listing.header)
        for entry in listing:      # fetches pages as needed
            add_row(entry)
    """

    def __init__(
        self,
        ydl: Any,
        header: PlaylistHeader,
        entries: Iterator[dict[str, Any]],
        cancel: threading.Event | None,
        in_use: AbstractContextManager[None],
    ) -> None:
        self._ydl = ydl
        self._in_use = in_use  # left again in close()
        self.header = header
        self._entries = entries
        self._cancel = cancel
        self._closed = False

    def __iter__(self) -> Iterator[PlaylistEntry]:
        index = 0
        try:
            for raw in self._entries:
                if self._cancel is not None and self._cancel.is_set():
                    raise ProbeCancelled("Listing cancelled")
                if not isinstance(raw, dict):
                    continue
                entry = PlaylistEntry.from_flat(raw, index + 1)
                if entry is None:
                    continue
                index += 1
                yield entry
        except _ytdlp_errors() as exc:
            raise ProbeError(clean_message(exc)) from exc

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._ydl.__exit__(None, None, None)
            finally:
                self._in_use.__exit__(None, None, None)

    def __enter__(self) -> PlaylistListing:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def list_playlist(
    url: YouTubeUrl | str,
    base_opts: dict[str, Any] | None = None,
    *,
    cancel: threading.Event | None = None,
    limit: int | None = None,
) -> PlaylistListing:
    """Start a flat listing of a playlist or channel tab.

    A video link that also names a playlist (``&list=``) lists that playlist.
    ``limit`` caps the number of entries (useful for endless Mixes).
    """
    parsed = _as_url(url)
    if parsed.kind is UrlKind.VIDEO:
        if not parsed.playlist_url:
            raise ValueError("list_playlist needs a playlist or channel link")
        target = parsed.playlist_url
    else:
        target = parsed.canonical_url

    overrides: dict[str, Any] = {"extract_flat": "in_playlist", "lazy_playlist": True}
    if limit is not None:
        overrides["playlistend"] = limit

    in_use = ytdlp_runtime.in_use()
    in_use.__enter__()
    try:
        return _open_listing(target, build_opts(base_opts, **overrides), cancel, limit, in_use)
    except BaseException:
        in_use.__exit__(None, None, None)
        raise


def _open_listing(
    target: str,
    opts: dict[str, Any],
    cancel: threading.Event | None,
    limit: int | None,
    in_use: AbstractContextManager[None],
) -> PlaylistListing:
    try:
        ydl = youtube_dl(opts)
    except CookieFileError as exc:
        raise ProbeError(str(exc)) from exc
    ydl.__enter__()
    try:
        info = ydl.extract_info(target, download=False, process=False)
        if not isinstance(info, dict) or info.get("_type") not in {"playlist", "multi_video"}:
            raise ProbeError("YouTube didn't return a playlist for this link")
        entries = info.get("entries") or iter(())
        if limit is not None:
            entries = _take(entries, limit)
        header = PlaylistHeader.from_info(info, target)
        return PlaylistListing(ydl, header, iter(entries), cancel, in_use)
    except _ytdlp_errors() as exc:
        ydl.__exit__(None, None, None)
        raise ProbeError(clean_message(exc)) from exc
    except BaseException:
        ydl.__exit__(None, None, None)
        raise


def _take(entries: Any, limit: int) -> Iterator[Any]:
    for n, entry in enumerate(entries):
        if n >= limit:
            return
        yield entry
