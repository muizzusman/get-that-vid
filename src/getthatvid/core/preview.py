"""What the preview card shows for a probed video (sweep_01.md M3.2). No Qt.

``describe(info, options)`` gives the card's text and badges;
``thumbnail_candidates(info)`` lists thumbnail URLs to try, best first, ending
with one YouTube always has.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from getthatvid.core.models import LiveStatus, VideoInfo
from getthatvid.core.options import SubtitleKind, VideoOptions
from getthatvid.core.times import format_date, format_duration, format_views


class Tone(StrEnum):
    """How a badge is coloured (the stylesheet maps these to theme tokens)."""

    NEUTRAL = "neutral"
    ACCENT = "accent"  # quality: 4K, HDR
    LIVE = "live"  # live now
    WARNING = "warning"  # upcoming, age-restricted


@dataclass(frozen=True)
class Badge:
    label: str
    tooltip: str
    tone: Tone = Tone.NEUTRAL


@dataclass(frozen=True)
class Preview:
    title: str
    channel: str
    duration: str  # the overlay on the thumbnail; "LIVE" / "" when there's none
    meta: str  # "1.2M views · 31 Jan 2024"
    badges: tuple[Badge, ...]


def _resolution_badge(options: VideoOptions | None) -> Badge | None:
    best = max(options.resolutions, default=0) if options else 0
    if best >= 4320:
        return Badge("8K", f"Available up to {best}p", Tone.ACCENT)
    if best >= 2160:
        return Badge("4K", f"Available up to {best}p", Tone.ACCENT)
    return None


def badges(info: VideoInfo, options: VideoOptions | None = None) -> tuple[Badge, ...]:
    found: list[Badge] = []
    if info.live_status is LiveStatus.IS_LIVE:
        found.append(Badge("LIVE", "Live now. It records from now (or from the start, in "
                           "Advanced) until you press Stop in the queue.",
                           Tone.LIVE))  # fmt: skip
    elif info.live_status is LiveStatus.IS_UPCOMING:
        found.append(Badge("Upcoming", "A scheduled stream or premiere that hasn't started. "
                           "The download waits for it, then records it.",
                           Tone.WARNING))  # fmt: skip
    elif info.live_status in (LiveStatus.WAS_LIVE, LiveStatus.POST_LIVE):
        found.append(Badge("Was live", "A recording of a live stream."))
    if info.is_short:
        found.append(Badge("Short", "A YouTube Short (vertical video)."))
    if (res := _resolution_badge(options)) is not None:
        found.append(res)
    if options is not None and options.hdr_available:
        found.append(Badge("HDR", "Has an HDR version. The default download is SDR, "
                           "which plays everywhere.", Tone.ACCENT))  # fmt: skip
    if options is not None and options.has_multiple_audio_tracks:
        names = ", ".join(t.label for t in options.audio_tracks[:6])
        more = "…" if len(options.audio_tracks) > 6 else ""
        found.append(Badge(f"{len(options.audio_tracks)} audio tracks",
                           f"Audio in: {names}{more}"))  # fmt: skip
    if options is not None and (subs := options.subtitles_of(SubtitleKind.MANUAL)):
        names = ", ".join(s.name for s in subs[:6]) + ("…" if len(subs) > 6 else "")
        found.append(Badge("CC", f"Subtitles: {names}"))
    if info.age_limit >= 18:
        found.append(Badge("18+", "Age-restricted: YouTube may ask you to sign in.",
                           Tone.WARNING))  # fmt: skip
    return tuple(found)


def describe(info: VideoInfo, options: VideoOptions | None = None) -> Preview:
    if info.live_status is LiveStatus.IS_LIVE:
        duration = "LIVE"
    elif info.live_status is LiveStatus.IS_UPCOMING or info.duration is None:
        duration = ""
    else:
        duration = format_duration(info.duration)
    meta = " · ".join(
        p for p in (format_views(info.view_count), format_date(info.upload_date)) if p
    )
    return Preview(
        title=info.title,
        channel=info.channel or "",
        duration=duration,
        meta=meta,
        badges=badges(info, options),
    )


def _thumb_score(t: dict[str, Any]) -> tuple[int, int]:
    pref = t.get("preference")
    width = t.get("width")
    return (pref if isinstance(pref, int) else -100, width if isinstance(width, int) else 0)


def thumbnail_candidates(info: VideoInfo, limit: int = 3) -> list[str]:
    """Thumbnail URLs to try in order. yt-dlp lists maxresdefault first, which
    some videos don't have; hqdefault.jpg always exists, so it comes last."""
    urls: list[str] = []
    if info.thumbnail:
        urls.append(info.thumbnail)
    thumbs = [t for t in info.raw.get("thumbnails") or [] if isinstance(t, dict) and t.get("url")]
    for t in sorted(thumbs, key=_thumb_score, reverse=True):
        width = t.get("width")
        if isinstance(width, int) and width < 320:  # too small for the card
            continue
        if t["url"] not in urls:
            urls.append(t["url"])
    urls = urls[:limit]
    fallback = f"https://i.ytimg.com/vi/{info.id}/hqdefault.jpg"
    if fallback not in urls:
        urls.append(fallback)
    return urls
