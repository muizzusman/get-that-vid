"""Turn a probed video's raw formats and captions into the choices the UI
offers (sweep_01.md M1.4; fixes audit findings F11 and F15).

``build_options(info)`` returns a ``VideoOptions`` with:

* video formats, plus the distinct resolutions, frame rates, aspect ratios
  and codecs they offer, and whether HDR is available;
* audio formats grouped into **audio tracks** keyed by
  ``language.kind`` (e.g. ``en.original``, ``es.dubbed``), so two tracks can
  never collide on one label (F11);
* subtitles in three groups: manual ones, the automatic captions in the
  video's own language, and machine-translated captions (F15), with names
  for every language and a search helper.

Formats nobody can use are dropped: storyboards, DRM, and audio codecs the
rest of the pipeline can't handle (IAMF immersive audio; yt-dlp currently
drops it too, this is a guard for when it starts listing it).

No Qt and no network here.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from getthatvid.core.languages import language_name
from getthatvid.core.models import VideoInfo

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
#  Codecs
# --------------------------------------------------------------------------- #


class VideoCodec(StrEnum):
    H264 = "h264"
    HEVC = "hevc"
    VP9 = "vp9"
    AV1 = "av1"
    OTHER = "other"


class AudioCodec(StrEnum):
    AAC = "aac"
    OPUS = "opus"
    VORBIS = "vorbis"
    MP3 = "mp3"
    AC3 = "ac3"
    EAC3 = "eac3"
    FLAC = "flac"
    IAMF = "iamf"
    OTHER = "other"


# Offered in this order in the UI (most compatible first).
VIDEO_CODEC_ORDER = (VideoCodec.H264, VideoCodec.VP9, VideoCodec.AV1, VideoCodec.HEVC)

_VIDEO_PREFIXES = (
    (("avc1", "avc3", "h264"), VideoCodec.H264),
    (("hev1", "hvc1", "hevc", "h265"), VideoCodec.HEVC),
    (("vp09", "vp9"), VideoCodec.VP9),
    (("av01", "av1"), VideoCodec.AV1),
)
_AUDIO_PREFIXES = (
    (("mp4a", "aac"), AudioCodec.AAC),
    (("opus",), AudioCodec.OPUS),
    (("vorbis",), AudioCodec.VORBIS),
    (("mp3", "mp4a.40.34"), AudioCodec.MP3),
    (("ac-3", "ac3"), AudioCodec.AC3),
    (("ec-3", "eac3"), AudioCodec.EAC3),
    (("flac",), AudioCodec.FLAC),
    (("iamf",), AudioCodec.IAMF),
)
# Audio codecs the merge/convert pipeline (M1.6) can handle.
USABLE_AUDIO = frozenset(AudioCodec) - {AudioCodec.IAMF, AudioCodec.OTHER}


def video_codec(vcodec: str | None) -> VideoCodec:
    v = (vcodec or "").lower()
    for prefixes, codec in _VIDEO_PREFIXES:
        if v.startswith(prefixes):
            return codec
    return VideoCodec.OTHER


def audio_codec(acodec: str | None) -> AudioCodec:
    a = (acodec or "").lower()
    if a == "mp4a.40.34":  # MP3 inside MP4
        return AudioCodec.MP3
    for prefixes, codec in _AUDIO_PREFIXES:
        if a.startswith(prefixes):
            return codec
    return AudioCodec.OTHER


def _has(codec: Any) -> bool:
    return isinstance(codec, str) and codec not in {"", "none"}


# --------------------------------------------------------------------------- #
#  Aspect ratio
# --------------------------------------------------------------------------- #

_ASPECTS = {
    "16:9": 16 / 9,
    "9:16": 9 / 16,
    "4:3": 4 / 3,
    "3:4": 3 / 4,
    "1:1": 1.0,
    "21:9": 64 / 27,
    "2:1": 2.0,
    "4:5": 4 / 5,
}


def aspect_label(width: int | None, height: int | None) -> str | None:
    """Nearest common ratio within 3%, else e.g. ``"2.39:1"``."""
    if not width or not height:
        return None
    ratio = width / height
    best = min(_ASPECTS.items(), key=lambda kv: abs(ratio - kv[1]))
    if abs(ratio - best[1]) / best[1] <= 0.03:
        return best[0]
    return f"{ratio:.2f}:1"


# --------------------------------------------------------------------------- #
#  Models
# --------------------------------------------------------------------------- #


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _intnum(value: Any) -> int | None:
    n = _num(value)
    return int(n) if n is not None else None


@dataclass(frozen=True)
class VideoFormat:
    format_id: str
    ext: str
    codec: VideoCodec
    vcodec: str
    width: int | None
    height: int | None
    fps: float | None
    dynamic_range: str  # "SDR", "HDR10", "HLG", ...
    tbr: float | None
    filesize: int | None  # exact or approximate bytes
    has_audio: bool
    protocol: str

    @property
    def is_hdr(self) -> bool:
        return self.dynamic_range.upper() != "SDR"

    @property
    def aspect(self) -> str | None:
        return aspect_label(self.width, self.height)

    @property
    def is_vertical(self) -> bool:
        return bool(self.width and self.height and self.height > self.width)

    @property
    def resolution(self) -> int | None:
        """The "p" number people use: the SHORT side. A 1080x1920 Short is 1080p."""
        if self.width and self.height:
            return min(self.width, self.height)
        return self.height


@dataclass(frozen=True)
class AudioFormat:
    format_id: str
    ext: str
    codec: AudioCodec
    acodec: str
    abr: float | None
    asr: int | None
    channels: int | None
    filesize: int | None
    track_key: str
    is_drc: bool  # YouTube's "dynamic range compressed" (volume-levelled) variant
    has_video: bool


class TrackKind(StrEnum):
    MAIN = "main"  # the only track (one language, or no language info)
    ORIGINAL = "original"
    DUBBED = "dubbed"
    AUTO_DUBBED = "auto-dubbed"
    DESCRIPTIVE = "descriptive"


_KIND_LABEL = {
    TrackKind.ORIGINAL: "original",
    TrackKind.DUBBED: "dubbed",
    TrackKind.AUTO_DUBBED: "auto-dubbed",
    TrackKind.DESCRIPTIVE: "audio description",
}


@dataclass(frozen=True)
class AudioTrack:
    key: str  # stable id, e.g. "en.original"; "main" when there's only one track
    language: str | None
    label: str  # e.g. "English (original)"
    kind: TrackKind
    is_default: bool


class SubtitleKind(StrEnum):
    MANUAL = "manual"  # uploaded by the creator
    AUTO = "auto"  # YouTube's speech recognition, in the video's own language
    TRANSLATED = "translated"  # machine translation of the auto captions


@dataclass(frozen=True)
class SubtitleTrack:
    lang: str  # the exact code yt-dlp needs (e.g. "en-orig", "pt-BR")
    name: str
    kind: SubtitleKind
    exts: tuple[str, ...]

    @property
    def key(self) -> str:
        """Unique across kinds, e.g. ``"manual:en"`` vs ``"auto:en-orig"``."""
        return f"{self.kind}:{self.lang}"

    @property
    def label(self) -> str:
        if self.kind is SubtitleKind.AUTO:
            return f"{self.name} (auto-generated)"
        if self.kind is SubtitleKind.TRANSLATED:
            return f"{self.name} (auto-translated)"
        return self.name


@dataclass(frozen=True)
class VideoOptions:
    video_formats: tuple[VideoFormat, ...]  # best first
    audio_formats: tuple[AudioFormat, ...]  # best first
    resolutions: tuple[int, ...]  # "p" numbers (short side), descending
    fps_values: tuple[int, ...]  # descending, rounded
    aspect_ratios: tuple[str, ...]
    video_codecs: tuple[VideoCodec, ...]  # in VIDEO_CODEC_ORDER
    hdr_available: bool
    audio_bitrates: tuple[int, ...]  # kbps, descending, of the default track
    max_audio_channels: int
    audio_tracks: tuple[AudioTrack, ...]  # default first
    subtitles: tuple[SubtitleTrack, ...]  # manual, then auto, then translated
    original_language: str | None
    # A stream or premiere that hasn't started: YouTube lists no formats yet,
    # so every choice is allowed and checked once it starts (M4.4).
    upcoming: bool = False

    @property
    def default_audio_track(self) -> AudioTrack | None:
        return self.audio_tracks[0] if self.audio_tracks else None

    @property
    def has_multiple_audio_tracks(self) -> bool:
        return len(self.audio_tracks) > 1

    def audio_track(self, key: str) -> AudioTrack | None:
        return next((t for t in self.audio_tracks if t.key == key), None)

    def subtitles_of(self, kind: SubtitleKind) -> tuple[SubtitleTrack, ...]:
        return tuple(s for s in self.subtitles if s.kind is kind)

    def subtitle(self, key: str) -> SubtitleTrack | None:
        return next((s for s in self.subtitles if s.key == key), None)

    def search_subtitles(self, query: str) -> tuple[SubtitleTrack, ...]:
        """Case-insensitive match on the language name or code."""
        q = query.strip().lower()
        if not q:
            return self.subtitles
        return tuple(s for s in self.subtitles if q in s.name.lower() or q in s.lang.lower())


# --------------------------------------------------------------------------- #
#  Building
# --------------------------------------------------------------------------- #


def _usable(f: dict[str, Any]) -> bool:
    if not f.get("format_id") or f.get("has_drm"):
        return False
    if f.get("protocol") == "mhtml" or f.get("vcodec") == "images":  # storyboards
        return False
    return _has(f.get("vcodec")) or _has(f.get("acodec"))


def _filesize(f: dict[str, Any]) -> int | None:
    return _intnum(f.get("filesize")) or _intnum(f.get("filesize_approx"))


_NOTE_WORDS_RE = re.compile(
    r"\b(original|dubbed-auto|dubbed|descriptive|default|secondary)\b", re.IGNORECASE
)
_EMPTY_PARENS_RE = re.compile(r"\(\s*\)")


def _track_name(note_head: str, language: str | None) -> str:
    """``"English (US) original (default)"`` -> ``"English (US)"``.

    The note is only trusted when it actually names the language (it can also
    be a quality word like "low" or "360p"); otherwise the language table is used.
    """
    fallback = language_name(language)
    name = _EMPTY_PARENS_RE.sub("", _NOTE_WORDS_RE.sub("", note_head))
    name = re.sub(r"\s{2,}", " ", name).strip(" ,")
    base_name = fallback.split(" (")[0].lower()
    return name if name and name.lower().startswith(base_name) else fallback


def _track_of(f: dict[str, Any]) -> tuple[str, str | None, TrackKind, str, bool]:
    """(key, language, kind, display name, is_default) for an audio-carrying format."""
    note = str(f.get("format_note") or "")
    head = note.split(",")[0].strip()
    low = note.lower()
    lang = f.get("language") if isinstance(f.get("language"), str) else None
    pref = f.get("language_preference")

    if "original" in low or (isinstance(pref, int) and pref >= 10):
        kind = TrackKind.ORIGINAL
    elif "descriptive" in low:
        kind = TrackKind.DESCRIPTIVE
    elif "dubbed-auto" in low or "auto-dubbed" in low:
        kind = TrackKind.AUTO_DUBBED
    else:
        kind = TrackKind.DUBBED
    return f"{lang}.{kind}", lang, kind, _track_name(head, lang), "(default)" in low


def _build_tracks(
    audio_dicts: list[dict[str, Any]],
) -> tuple[list[AudioTrack], dict[str, str]]:
    """Group formats into tracks. Returns (tracks default-first, format_id -> key).

    Tracks come from audio-only formats. Formats that also carry video (e.g.
    the old 360p "18") join the matching track instead of creating one: their
    notes say "360p", not which dub they are.
    """
    audio_only = [f for f in audio_dicts if not _has(f.get("vcodec"))] or audio_dicts
    languages = {f.get("language") for f in audio_only if isinstance(f.get("language"), str)}

    if len(languages) <= 1:
        lang = next(iter(languages), None)
        label = language_name(lang) if lang else "Default"
        main = AudioTrack("main", lang, label, TrackKind.MAIN, True)
        return ([main] if audio_dicts else []), {f["format_id"]: "main" for f in audio_dicts}

    tracks: dict[str, AudioTrack] = {}
    mapping: dict[str, str] = {}
    for f in audio_only:
        key, lang, kind, name, is_default = _track_of(f)
        mapping[f["format_id"]] = key
        existing = tracks.get(key)
        if existing is None:
            label = f"{name} ({_KIND_LABEL[kind]})"
            tracks[key] = AudioTrack(key, lang, label, kind, is_default)
        elif is_default and not existing.is_default:
            tracks[key] = AudioTrack(key, lang, existing.label, kind, True)

    # Labels must be unique even if YouTube names two tracks the same way.
    seen: dict[str, int] = {}
    for t in tracks.values():
        seen[t.label] = seen.get(t.label, 0) + 1
    for key, t in list(tracks.items()):
        if seen[t.label] > 1:
            tracks[key] = AudioTrack(
                key, t.language, f"{t.label} [{t.language}]", t.kind, t.is_default
            )

    def order(t: AudioTrack) -> tuple[int, int, str]:
        return (0 if t.is_default else 1, 0 if t.kind is TrackKind.ORIGINAL else 1, t.label)

    ordered = sorted(tracks.values(), key=order)

    # Muxed formats: same-language original track, else same language, else default.
    for f in audio_dicts:
        if f["format_id"] in mapping:
            continue
        lang = f.get("language")
        same_lang = [t for t in ordered if t.language == lang]
        target = next((t for t in same_lang if t.kind is TrackKind.ORIGINAL), None)
        mapping[f["format_id"]] = (target or (same_lang or ordered)[0]).key

    return ordered, mapping


def _exts(tracks: Iterable[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(t["ext"] for t in tracks if isinstance(t.get("ext"), str)))


def _build_subtitles(raw: dict[str, Any]) -> tuple[list[SubtitleTrack], str | None]:
    manual_raw = {k: v for k, v in (raw.get("subtitles") or {}).items() if k != "live_chat"}
    auto_raw = raw.get("automatic_captions") or {}

    orig_keys = [k for k in auto_raw if k.endswith("-orig")]
    original = raw.get("language") if isinstance(raw.get("language"), str) else None
    if original is None and orig_keys:
        original = orig_keys[0].removesuffix("-orig")

    manual = [
        SubtitleTrack(
            lang,
            (tracks[0].get("name") if tracks else None) or language_name(lang),
            SubtitleKind.MANUAL,
            _exts(tracks),
        )
        for lang, tracks in manual_raw.items()
    ]
    auto: list[SubtitleTrack] = []
    translated: list[SubtitleTrack] = []
    for lang, tracks in auto_raw.items():
        base = lang.removesuffix("-orig")
        if lang.endswith("-orig"):
            auto.append(SubtitleTrack(lang, language_name(base), SubtitleKind.AUTO, _exts(tracks)))
        elif original and lang == original and orig_keys:
            continue  # same speech-recognition track as "<lang>-orig"; don't list it twice
        elif original and lang == original:
            auto.append(SubtitleTrack(lang, language_name(lang), SubtitleKind.AUTO, _exts(tracks)))
        else:
            translated.append(
                SubtitleTrack(lang, language_name(lang), SubtitleKind.TRANSLATED, _exts(tracks))
            )

    by_name = lambda s: (s.name.lower(), s.lang)  # noqa: E731
    return sorted(manual, key=by_name) + auto + sorted(translated, key=by_name), original


def build_options(info: VideoInfo | dict[str, Any]) -> VideoOptions:
    raw = info.raw if isinstance(info, VideoInfo) else info
    formats = [f for f in raw.get("formats") or [] if isinstance(f, dict) and _usable(f)]

    # --- audio (audio-only and muxed formats carry audio)
    audio_dicts = []
    for f in formats:
        if not _has(f.get("acodec")):
            continue
        codec = audio_codec(f.get("acodec"))
        if codec not in USABLE_AUDIO:
            log.debug("Skipping format %s with unsupported audio %s", f["format_id"], f["acodec"])
            continue
        audio_dicts.append(f)
    tracks, track_of = _build_tracks(audio_dicts)

    audio_formats = [
        AudioFormat(
            format_id=f["format_id"],
            ext=str(f.get("ext") or ""),
            codec=audio_codec(f.get("acodec")),
            acodec=str(f["acodec"]),
            abr=_num(f.get("abr")) or _num(f.get("tbr")),
            asr=_intnum(f.get("asr")),
            channels=_intnum(f.get("audio_channels")),
            filesize=_filesize(f),
            track_key=track_of[f["format_id"]],
            is_drc="drc" in f["format_id"].lower() or "DRC" in str(f.get("format_note") or ""),
            has_video=_has(f.get("vcodec")),
        )
        for f in audio_dicts
    ]
    audio_formats.sort(key=lambda a: (a.has_video, a.is_drc, -(a.abr or 0)))

    # --- video
    video_formats = [
        VideoFormat(
            format_id=f["format_id"],
            ext=str(f.get("ext") or ""),
            codec=video_codec(f.get("vcodec")),
            vcodec=str(f["vcodec"]),
            width=_intnum(f.get("width")),
            height=_intnum(f.get("height")),
            fps=_num(f.get("fps")),
            dynamic_range=str(f.get("dynamic_range") or "SDR"),
            tbr=_num(f.get("tbr")),
            filesize=_filesize(f),
            has_audio=_has(f.get("acodec")) and f["format_id"] in track_of,
            protocol=str(f.get("protocol") or ""),
        )
        for f in formats
        if _has(f.get("vcodec"))
    ]
    video_formats.sort(key=lambda v: (-(v.resolution or 0), -(v.fps or 0), -(v.tbr or 0)))

    default_key = tracks[0].key if tracks else None
    default_audio_only = [
        a for a in audio_formats if a.track_key == default_key and not a.has_video and not a.is_drc
    ]
    subtitles, original = _build_subtitles(raw)

    return VideoOptions(
        upcoming=raw.get("live_status") == "is_upcoming" and not formats,
        video_formats=tuple(video_formats),
        audio_formats=tuple(audio_formats),
        resolutions=tuple(
            sorted({v.resolution for v in video_formats if v.resolution}, reverse=True)
        ),
        fps_values=tuple(sorted({round(v.fps) for v in video_formats if v.fps}, reverse=True)),
        aspect_ratios=tuple(sorted({v.aspect for v in video_formats if v.aspect})),
        video_codecs=tuple(
            c for c in VIDEO_CODEC_ORDER if any(v.codec is c for v in video_formats)
        ),
        hdr_available=any(v.is_hdr for v in video_formats),
        audio_bitrates=tuple(
            sorted({round(a.abr) for a in default_audio_only if a.abr}, reverse=True)
        ),
        max_audio_channels=max((a.channels or 2 for a in audio_formats), default=0),
        audio_tracks=tuple(tracks),
        subtitles=tuple(subtitles),
        original_language=original,
    )
