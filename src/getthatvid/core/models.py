"""Typed views of what yt-dlp returns.

M1.3 adds the probe results (``VideoInfo``, ``PlaylistHeader``,
``PlaylistEntry``). M1.4 adds format/audio/subtitle options and ``JobSpec``.

The raw yt-dlp dict is kept on ``VideoInfo.raw`` for later steps that need
fields not modelled here; it is excluded from equality and repr.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class LiveStatus(StrEnum):
    NOT_LIVE = "not_live"
    IS_LIVE = "is_live"
    IS_UPCOMING = "is_upcoming"  # premiere or scheduled stream
    WAS_LIVE = "was_live"
    POST_LIVE = "post_live"  # just ended, still processing
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: Any) -> LiveStatus:
        try:
            return cls(value) if value else cls.NOT_LIVE
        except ValueError:
            return cls.UNKNOWN


def _float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _is_short_url(url: str | None) -> bool:
    return bool(url and "/shorts/" in url)


SHORT_MAX_DURATION_S = 180  # YouTube allows Shorts up to 3 minutes


def _looks_like_short(info: dict[str, Any]) -> bool:
    """Vertical and at most 3 minutes: how YouTube defines a Short."""
    width, height, duration = (
        _int(info.get("width")),
        _int(info.get("height")),
        info.get("duration"),
    )
    return bool(
        width
        and height
        and height > width
        and isinstance(duration, int | float)
        and 0 < duration <= SHORT_MAX_DURATION_S
    )


@dataclass(frozen=True)
class VideoInfo:
    """One video's metadata from a full (non-flat) probe."""

    id: str
    title: str
    source_url: str  # what the probe was asked for; ties a fetch to its URL (F02)
    webpage_url: str
    channel: str | None = None
    channel_id: str | None = None
    duration: float | None = None  # may be fractional (F05)
    upload_date: str | None = None  # YYYYMMDD
    view_count: int | None = None
    thumbnail: str | None = None
    live_status: LiveStatus = LiveStatus.NOT_LIVE
    availability: str | None = None  # public, unlisted, private, needs_auth, ...
    age_limit: int = 0
    is_short: bool = False
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False, hash=False)

    @property
    def url(self) -> str:
        """Canonical watch URL built from the ID (never from the URL box)."""
        return f"https://www.youtube.com/watch?v={self.id}"

    @classmethod
    def from_info(
        cls, info: dict[str, Any], source_url: str, *, is_short_hint: bool = False
    ) -> VideoInfo:
        """``is_short_hint``: the pasted link was a /shorts/ link (the probe
        itself fetches the plain watch URL, so the info dict can't tell)."""
        webpage_url = _str(info.get("webpage_url")) or source_url
        return cls(
            id=info["id"],
            title=_str(info.get("title")) or info["id"],
            source_url=source_url,
            webpage_url=webpage_url,
            channel=_str(info.get("channel")) or _str(info.get("uploader")),
            channel_id=_str(info.get("channel_id")),
            duration=_float(info.get("duration")),
            upload_date=_str(info.get("upload_date")),
            view_count=_int(info.get("view_count")),
            thumbnail=_str(info.get("thumbnail")),
            live_status=LiveStatus.parse(info.get("live_status")),
            availability=_str(info.get("availability")),
            age_limit=_int(info.get("age_limit")) or 0,
            is_short=is_short_hint
            or _is_short_url(source_url)
            or _is_short_url(_str(info.get("original_url")))
            or _looks_like_short(info),
            raw=info,
        )


@dataclass(frozen=True)
class PlaylistHeader:
    """A playlist's or channel tab's own details (before its entries)."""

    id: str
    title: str
    url: str
    channel: str | None = None
    count: int | None = None  # YouTube's reported count; may be None or approximate

    @classmethod
    def from_info(cls, info: dict[str, Any], url: str) -> PlaylistHeader:
        return cls(
            id=_str(info.get("id")) or "",
            title=_str(info.get("title")) or url,
            url=_str(info.get("webpage_url")) or url,
            channel=_str(info.get("channel")) or _str(info.get("uploader")),
            count=_int(info.get("playlist_count")),
        )


@dataclass(frozen=True)
class PlaylistEntry:
    """One video in a playlist, from a fast flat listing (no formats)."""

    index: int  # 1-based position in the listing
    id: str
    title: str
    url: str
    duration: float | None = None
    channel: str | None = None
    live_status: LiveStatus = LiveStatus.NOT_LIVE
    availability: str | None = None
    is_short: bool = False
    problem: str | None = None  # why it can't be downloaded, when a lookup failed (M3.8)

    @property
    def is_unavailable(self) -> bool:
        """Private or deleted videos show up in listings with placeholder titles."""
        if self.problem:
            return True
        return self.title in {"[Private video]", "[Deleted video]"} or self.availability in {
            "private",
            "needs_auth",
            "premium_only",
            "subscriber_only",
        }

    @classmethod
    def from_flat(cls, entry: dict[str, Any], index: int) -> PlaylistEntry | None:
        """Build from a flat entry; None for entries that aren't videos."""
        video_id = _str(entry.get("id"))
        if not video_id or len(video_id) != 11:  # nested playlists/channels, junk
            return None
        url = _str(entry.get("url")) or f"https://www.youtube.com/watch?v={video_id}"
        return cls(
            index=index,
            id=video_id,
            title=_str(entry.get("title")) or video_id,
            url=url,
            duration=_float(entry.get("duration")),
            channel=_str(entry.get("channel")) or _str(entry.get("uploader")),
            live_status=LiveStatus.parse(entry.get("live_status")),
            availability=_str(entry.get("availability")),
            is_short=_is_short_url(url),
        )
