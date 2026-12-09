"""What the Simple and Advanced options offer, and the one-line plan (sweep_01.md M3.3).

* ``Preset`` and ``preset_spec``: the Simple presets as JobSpecs, and which of
  them make sense for a video (``available_presets``: a "720p" preset on a
  720p video would just repeat "Best").
* ``plan(spec, info, options)``: exactly what will happen, for the line under
  the options: "1080p · H.264 · MP4 · no re-encode", the expected size, and
  extra lines for the clip, subtitles and anything that won't work.
* ``storyboard_frame(info, t)``: where YouTube's storyboard sprite holds the
  frame at *t* seconds, for the clip-range seek preview.

Specs are always built from the fetched ``VideoInfo``, so the job downloads
the video that was shown, whatever the URL box says now (F02).

No Qt here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from getthatvid.core.jobspec import AudioOutput, DownloadMode, JobSpec, SubtitleFormat
from getthatvid.core.models import LiveStatus, VideoInfo
from getthatvid.core.options import VideoOptions
from getthatvid.core.output import describe
from getthatvid.core.selector import build_selection, choose_formats
from getthatvid.core.times import format_size, format_time

log = logging.getLogger(__name__)


class Preset(StrEnum):
    BEST = "best"
    P1080 = "1080p"
    P720 = "720p"
    P480 = "480p"
    MP3 = "mp3"
    M4A = "m4a"


PRESET_LABEL = {
    Preset.BEST: "Best (plays everywhere)",
    Preset.P1080: "1080p",
    Preset.P720: "720p",
    Preset.P480: "480p",
    Preset.MP3: "Audio · MP3",
    Preset.M4A: "Audio · M4A (original quality)",
}
PRESET_HINT = {
    Preset.BEST: "The highest quality, saved as an MP4 that plays on Windows, phones and TVs.",
    Preset.P1080: "Full HD. A good balance of quality and file size.",
    Preset.P720: "HD. Smaller files.",
    Preset.P480: "Smallest video files.",
    Preset.MP3: "Just the sound, as an MP3 that plays anywhere.",
    Preset.M4A: "Just the sound, as YouTube sent it (no quality lost to re-encoding).",
}
_PRESET_HEIGHT = {Preset.P1080: 1080, Preset.P720: 720, Preset.P480: 480}


def available_presets(options: VideoOptions) -> list[Preset]:
    """The presets worth showing for this video, in order.

    A resolution preset is shown only when it actually limits something (the
    video goes higher) and the video has something at or below it, so a 720p
    video offers Best, 480p and the audio presets.
    """
    if options.upcoming:  # nothing to go by yet: offer the usual choices
        return [Preset.BEST, Preset.P1080, Preset.P720, Preset.P480, Preset.MP3, Preset.M4A]
    found: list[Preset] = []
    if options.video_formats:
        found.append(Preset.BEST)
        for preset, height in _PRESET_HEIGHT.items():
            res = options.resolutions
            if any(r > height for r in res) and any(r <= height for r in res):
                found.append(preset)
    if options.audio_formats:
        found += [Preset.MP3, Preset.M4A]
    return found


def preset_choices(preset: Preset) -> dict[str, Any]:
    """The JobSpec fields a preset sets. They hold for any video (no format,
    track or subtitle IDs), so playlists use them too (M3.4)."""
    if preset in (Preset.MP3, Preset.M4A):
        output = AudioOutput.MP3 if preset is Preset.MP3 else AudioOutput.M4A
        return {"mode": DownloadMode.AUDIO_ONLY, "audio_output": output, "embed_subtitles": False}
    return {"max_resolution": _PRESET_HEIGHT.get(preset)}


def preset_spec(preset: Preset, info: VideoInfo) -> JobSpec:
    return JobSpec.for_video(info, **preset_choices(preset))


# --- the plan line --------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    headline: str  # "1080p · H.264 · MP4 · no re-encode"
    size: str  # "about 85 MB", or "" when YouTube doesn't say
    details: tuple[str, ...]  # clip, subtitles, extras
    problems: tuple[str, ...]  # things that stop the download (JobSpec.problems)
    size_bytes: float | None = None  # the estimate behind *size* (M4.5's space check)

    @property
    def ok(self) -> bool:
        return not self.problems

    def text(self) -> str:
        head = self.headline + (f" · {self.size}" if self.size else "")
        return "\n".join([head, *self.details])


def _ready(raw: Mapping[str, Any]) -> dict[str, Any]:
    """yt-dlp's format chooser wants a few keys a probe always has; fill them in
    for info dicts that were trimmed (tests, old cache entries)."""
    info = dict(raw)
    info.setdefault("_type", "video")
    info.setdefault("extractor", "youtube")
    info.setdefault("extractor_key", "Youtube")
    return info


def chosen_formats(spec: JobSpec, info: VideoInfo) -> list[dict[str, Any]]:
    """The format dict(s) the download would use, or [] if that can't be worked out."""
    if not info.raw.get("formats"):
        return []
    try:
        return choose_formats(_ready(info.raw), build_selection(spec))
    except Exception:  # an odd format list must never break the options panel
        log.debug("Couldn't work out the formats for %s", spec.video_id, exc_info=True)
        return []


def estimated_size(
    chosen: Sequence[Mapping[str, Any]], duration: float | None, spec: JobSpec
) -> float | None:
    sizes = [f.get("filesize") or f.get("filesize_approx") for f in chosen]
    if not sizes or not all(isinstance(s, int | float) and s > 0 for s in sizes):
        return None
    total = float(sum(sizes))  # type: ignore[arg-type]
    if spec.clip is not None and duration:
        total *= min(1.0, (spec.clip.end - spec.clip.start) / duration)
    return total


def _subtitle_line(spec: JobSpec, options: VideoOptions) -> str | None:
    if not spec.subtitles:
        return None
    names = [t.label for k in spec.subtitles if (t := options.subtitle(k)) is not None]
    if not names:
        return None
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    if spec.embed_subtitles and spec.mode is not DownloadMode.AUDIO_ONLY:
        return f"Subtitles in the file: {shown}"
    ext = "SRT" if spec.subtitle_format is SubtitleFormat.SRT else "VTT"
    return f"Subtitles as separate {ext} files: {shown}"


def starts_in(seconds: float) -> str:
    """ "in 5 min", "in 2 h 10 min", "in 3 days" for a scheduled start."""
    if seconds < 60:
        return "in under a minute"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"in {minutes} min"
    if minutes < 24 * 60:
        h, m = divmod(minutes, 60)
        return f"in {h} h {m} min" if m else f"in {h} h"
    days = round(minutes / (24 * 60))
    return f"in {days} day" if days == 1 else f"in {days} days"


def live_line(spec: JobSpec, info: VideoInfo, now: float | None = None) -> str | None:
    """What happens with a live stream or one that hasn't started (M4.4)."""
    where = "from the start" if spec.live_from_start else "from now"
    if info.live_status is LiveStatus.IS_LIVE:
        return f"Live: records {where} until you press Stop"
    if info.live_status is LiveStatus.IS_UPCOMING:
        when = info.raw.get("release_timestamp")
        if isinstance(when, int | float):
            left = when - (time.time() if now is None else now)
            if left > 0:
                return f"Not started: waits for it ({starts_in(left)}), then records it"
        return "Not started: waits for it, then records it"
    return None


def plan(spec: JobSpec, info: VideoInfo, options: VideoOptions) -> Plan:
    chosen = chosen_formats(spec, info)
    if chosen:
        headline = describe(spec, chosen)
    elif spec.mode is DownloadMode.AUDIO_ONLY:
        headline = f"Audio · {spec.audio_output.value.upper()}"
    else:
        headline = "Best available · MP4"
    size = estimated_size(chosen, info.duration, spec)
    details: list[str] = []
    if spec.clip is not None:
        length = format_time(spec.clip.end - spec.clip.start)
        details.append(
            f"Only {format_time(spec.clip.start)}–{format_time(spec.clip.end)} ({length})"
        )
    if spec.mode is not DownloadMode.AUDIO_ONLY and spec.audio_track is not None:
        track = options.audio_track(spec.audio_track)
        default = options.default_audio_track
        if track is not None and (default is None or track.key != default.key):
            details.append(f"Audio: {track.label}")
    if (line := _subtitle_line(spec, options)) is not None:
        details.append(line)
    if spec.filename:
        details.append(f"Named from: {spec.filename}")
    if (line := live_line(spec, info)) is not None:
        details.append(line)
    return Plan(
        headline=headline,
        size=f"about {format_size(size)}" if size else "",
        details=tuple(details),
        problems=tuple(spec.problems(options)),
        size_bytes=size,
    )


# --- storyboard (clip seek preview) ---------------------------------------------------


@dataclass(frozen=True)
class StoryboardFrame:
    url: str  # the sprite sheet image
    x: int  # tile position inside the sheet, in pixels
    y: int
    width: int
    height: int


def _storyboards(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    boards = []
    for f in raw.get("formats") or []:
        if f.get("format_note") != "storyboard":
            continue
        if not (f.get("rows") and f.get("columns") and f.get("width") and f.get("fragments")):
            continue
        boards.append(f)
    return sorted(boards, key=lambda f: f["width"], reverse=True)


def storyboard_frame(info: VideoInfo, seconds: float) -> StoryboardFrame | None:
    """The storyboard tile closest to *seconds*, from the sharpest storyboard."""
    boards = _storyboards(info.raw)
    if not boards:
        return None
    board = boards[0]
    rows, cols = int(board["rows"]), int(board["columns"])
    per_sheet = rows * cols
    fragments = board["fragments"]
    first = float(fragments[0].get("duration") or 0)
    fps = board.get("fps")
    interval = 1 / fps if fps else (first / per_sheet if first else 0)
    if interval <= 0:
        return None
    t = max(0.0, seconds)
    start = 0.0
    for i, frag in enumerate(fragments):
        length = float(frag.get("duration") or first)
        if t < start + length or i == len(fragments) - 1:
            tile = min(int((t - start) / interval), per_sheet - 1)
            url = frag.get("url") or (board.get("url") or "") + (frag.get("path") or "")
            if not url:
                return None
            w, h = int(board["width"]), int(board.get("height") or board["width"] * 9 // 16)
            return StoryboardFrame(url, (tile % cols) * w, (tile // cols) * h, w, h)
        start += length
    return None  # pragma: no cover - the loop always returns on the last fragment


__all__ = [
    "PRESET_HINT",
    "PRESET_LABEL",
    "Plan",
    "Preset",
    "StoryboardFrame",
    "available_presets",
    "chosen_formats",
    "estimated_size",
    "plan",
    "preset_choices",
    "preset_spec",
    "storyboard_frame",
]
