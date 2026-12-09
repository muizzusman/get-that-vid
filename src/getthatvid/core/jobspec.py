"""``JobSpec``: everything needed to run one download, decided up front.

A spec is built from the **fetched** ``VideoInfo`` (or a playlist entry), not
from the URL box. It stores the video ID and builds its URL from that, so
editing the URL box after fetching can never make a job download a different
video than the one whose title and options were shown (audit finding F02).

Specs are plain data: ``to_dict()``/``from_dict()`` round-trip through JSON
for the queue database (M2.1). M1.5 turns a spec into a yt-dlp format
selector, M1.6 into post-processing steps.

No Qt here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from enum import StrEnum
from typing import Any

from getthatvid.core.models import LiveStatus, PlaylistEntry, VideoInfo
from getthatvid.core.options import SubtitleKind, VideoOptions
from getthatvid.core.urls import VIDEO_ID_RE


class DownloadMode(StrEnum):
    VIDEO = "video"  # video + audio
    VIDEO_ONLY = "video_only"
    AUDIO_ONLY = "audio_only"


class CodecChoice(StrEnum):
    AUTO = "auto"  # "plays everywhere" rules (M1.6)
    H264 = "h264"
    HEVC = "hevc"
    VP9 = "vp9"
    AV1 = "av1"


class Container(StrEnum):
    AUTO = "auto"  # MP4 (D21); only relevant for video
    MP4 = "mp4"
    MKV = "mkv"
    WEBM = "webm"


class AudioOutput(StrEnum):
    """Audio-only output format. ORIGINAL keeps YouTube's file (no re-encode)."""

    ORIGINAL = "original"
    M4A = "m4a"
    MP3 = "mp3"
    OPUS = "opus"
    WAV = "wav"
    FLAC = "flac"


class SubtitleFormat(StrEnum):
    """File format for subtitles saved next to the video (not embedded)."""

    SRT = "srt"
    VTT = "vtt"


@dataclass(frozen=True)
class ClipRange:
    start: float  # seconds
    end: float

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"Invalid clip range {self.start}-{self.end}")


@dataclass(frozen=True)
class JobSpec:
    video_id: str
    title: str

    mode: DownloadMode = DownloadMode.VIDEO
    # Video
    max_resolution: int | None = None  # "p" number (short side); None = best available
    max_fps: int | None = None
    aspect: str | None = None  # e.g. "16:9"; None = any
    codec: CodecChoice = CodecChoice.AUTO
    container: Container = Container.AUTO
    prefer_hdr: bool = False  # default SDR: plays everywhere (D7)
    # Audio
    audio_track: str | None = None  # AudioTrack.key; None = the default track
    max_abr: int | None = None  # kbps
    audio_output: AudioOutput = AudioOutput.ORIGINAL
    # Subtitles: SubtitleTrack.key values, e.g. ("manual:en", "auto:en-orig")
    subtitles: tuple[str, ...] = ()
    embed_subtitles: bool = True
    # Separate files use this format; audio-only jobs always get separate files (M4.2).
    subtitle_format: SubtitleFormat = SubtitleFormat.SRT
    # Clip
    clip: ClipRange | None = None
    # Live streams (M4.4): record from the start instead of from now, and wait
    # for an upcoming stream or premiere to start instead of failing.
    live_from_start: bool = False
    wait_for_start: bool = True
    # The user chose "Download anyway" when told the drive looked too full (M4.5).
    skip_space_check: bool = False
    # Extras (M4.1)
    embed_thumbnail: bool = True
    embed_metadata: bool = True
    embed_chapters: bool = True
    # Naming / grouping
    filename: str | None = None  # overrides the settings template for this job
    playlist_id: str | None = None
    playlist_title: str | None = None
    playlist_index: int | None = None

    def __post_init__(self) -> None:
        if not VIDEO_ID_RE.match(self.video_id):
            raise ValueError(f"Not a YouTube video ID: {self.video_id!r}")

    # --- identity ----------------------------------------------------------

    @property
    def url(self) -> str:
        """Always built from the ID: the fetched video, never the URL box (F02)."""
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def from_playlist(self) -> bool:
        return self.playlist_id is not None

    @property
    def manual_subtitle_langs(self) -> tuple[str, ...]:
        return _langs(self.subtitles, SubtitleKind.MANUAL)

    @property
    def auto_subtitle_langs(self) -> tuple[str, ...]:
        """Auto-generated and auto-translated captions both come from yt-dlp's
        ``writeautomaticsub``."""
        return _langs(self.subtitles, SubtitleKind.AUTO) + _langs(
            self.subtitles, SubtitleKind.TRANSLATED
        )

    # --- construction --------------------------------------------------------

    @classmethod
    def for_video(cls, info: VideoInfo, **choices: Any) -> JobSpec:
        if info.live_status is LiveStatus.IS_UPCOMING:
            # Waiting is checked once a minute or so, so record from the start
            # to keep the first moments.
            choices.setdefault("live_from_start", True)
        return cls(video_id=info.id, title=info.title, **choices)

    @classmethod
    def for_entry(
        cls,
        entry: PlaylistEntry,
        *,
        playlist_id: str | None = None,
        playlist_title: str | None = None,
        **choices: Any,
    ) -> JobSpec:
        return cls(
            video_id=entry.id,
            title=entry.title,
            playlist_id=playlist_id,
            playlist_title=playlist_title,
            playlist_index=entry.index,
            **choices,
        )

    def with_changes(self, **changes: Any) -> JobSpec:
        return replace(self, **changes)

    # --- checks ----------------------------------------------------------------

    def problems(self, options: VideoOptions) -> list[str]:
        """Choices that don't exist for this video (empty list = all fine).

        Playlist jobs are checked per video at download time instead, since
        each video in a playlist offers different formats.
        """
        found: list[str] = []
        if self.audio_track is not None and options.audio_track(self.audio_track) is None:
            found.append(f"Audio track {self.audio_track!r} isn't available for this video")
        missing_subs = [k for k in self.subtitles if options.subtitle(k) is None]
        if missing_subs:
            found.append(f"Subtitles not available: {', '.join(missing_subs)}")
        if options.upcoming:
            pass  # no formats until it starts
        elif self.mode is not DownloadMode.AUDIO_ONLY:
            if not options.video_formats:
                found.append("This video has no video streams")
            if self.aspect is not None and self.aspect not in options.aspect_ratios:
                found.append(f"Aspect ratio {self.aspect} isn't available")
        if (
            not options.upcoming
            and self.mode is not DownloadMode.VIDEO_ONLY
            and not options.audio_formats
        ):
            found.append("This video has no audio streams")
        if self.container is Container.WEBM and self.codec in (CodecChoice.H264, CodecChoice.HEVC):
            found.append(f"{self.codec.value.upper()} can't go in a WebM file; pick MP4 or MKV")
        return found

    # --- serialisation -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["subtitles"] = list(self.subtitles)
        return {k: (v.value if isinstance(v, StrEnum) else v) for k, v in data.items()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JobSpec:
        known = {f.name: f for f in fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, value in data.items():
            if key not in known:
                continue  # written by a newer version; ignore
            kwargs[key] = value
        for name, enum in _ENUM_FIELDS.items():
            if name in kwargs:
                kwargs[name] = enum(kwargs[name])
        if kwargs.get("clip") is not None:
            kwargs["clip"] = ClipRange(**kwargs["clip"])
        if "subtitles" in kwargs:
            kwargs["subtitles"] = tuple(kwargs["subtitles"])
        return cls(**kwargs)


_ENUM_FIELDS: dict[str, type[StrEnum]] = {
    "mode": DownloadMode,
    "codec": CodecChoice,
    "container": Container,
    "audio_output": AudioOutput,
    "subtitle_format": SubtitleFormat,
}


def _langs(keys: tuple[str, ...], kind: SubtitleKind) -> tuple[str, ...]:
    prefix = f"{kind}:"
    return tuple(k.removeprefix(prefix) for k in keys if k.startswith(prefix))


__all__ = [
    "AudioOutput",
    "ClipRange",
    "CodecChoice",
    "Container",
    "DownloadMode",
    "JobSpec",
    "SubtitleFormat",
]
