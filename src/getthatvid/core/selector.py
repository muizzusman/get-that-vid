"""Turn a JobSpec into yt-dlp's ``format`` and ``format_sort`` options.

The selection never names format IDs. It is built from filters (language,
codec, aspect ratio) and sort preferences (resolution, fps, HDR, bitrate), so
the same spec works for a single video and for every entry of a playlist, and
keeps working if YouTube renumbers formats between the probe and the download.

How a choice is expressed:

* Limits the user picks as a maximum (resolution, fps, audio bitrate) are sort
  preferences, e.g. ``res:1080``: yt-dlp takes the best format at or below the
  limit and only goes above it when nothing smaller exists.
* Choices that pick *which* stream (audio track, codec, aspect ratio) are
  filters, each followed by looser fallbacks, so a playlist entry that lacks
  the choice still downloads instead of failing.
* Every video alternative gets the full audio choice attached, and the audio
  alternatives are wrapped in parentheses so ``/`` binds inside them.

Converting to the output the user asked for (MP3, a forced codec, ...) is the
post-processing step's job (M1.6); this module only picks the best source.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from getthatvid.core import ytdlp_runtime
from getthatvid.core.jobspec import AudioOutput, CodecChoice, Container, DownloadMode, JobSpec
from getthatvid.core.options import TrackKind

# yt-dlp filter for each codec choice (matched against the format's vcodec).
_CODEC_FILTER = {
    CodecChoice.H264: "[vcodec^=avc]",
    CodecChoice.HEVC: "[vcodec~='^(hev|hvc|h265)']",
    CodecChoice.VP9: "[vcodec~='^vp0?9']",
    CodecChoice.AV1: "[vcodec^=av01]",
}

# yt-dlp's format_note words for each audio track kind (see options._track_of).
_KIND_FILTER = {
    TrackKind.ORIGINAL: "[format_note*=original]",
    TrackKind.DESCRIPTIVE: "[format_note*=descriptive]",
    TrackKind.AUTO_DUBBED: "[format_note*=dubbed-auto]",
    TrackKind.DUBBED: (
        "[format_note!*=original][format_note!*=descriptive][format_note!*=dubbed-auto]"
    ),
}

_NO_DRC = "[format_id!*=drc]"  # YouTube's volume-levelled copies of each track
_AAC = "[acodec^=mp4a]"
_OPUS = "[acodec=opus]"
_WEBM_VIDEO = "[vcodec~='^(vp0?[89]|av01)']"  # what a WebM file can hold
_ASPECT_TOLERANCE = 0.03  # same as options.aspect_label


@dataclass(frozen=True)
class Selection:
    format: str
    format_sort: tuple[str, ...]

    def ytdlp_options(self) -> dict[str, Any]:
        return {"format": self.format, "format_sort": list(self.format_sort)}


def _quote(value: str) -> str:
    return "'" + value.replace("'", "") + "'"


def _alternatives(*options: str) -> list[str]:
    """Drop duplicates, keep order: the first is the strictest."""
    return list(dict.fromkeys(options))


def aspect_filter(label: str) -> str:
    """``"16:9"`` or ``"2.13:1"`` -> an aspect_ratio range filter (3% tolerance)."""
    try:
        w, h = (float(x) for x in label.split(":"))
        ratio = w / h
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"Not an aspect ratio: {label!r}") from exc
    lo, hi = ratio * (1 - _ASPECT_TOLERANCE), ratio * (1 + _ASPECT_TOLERANCE)
    return f"[aspect_ratio>={lo:.3f}][aspect_ratio<={hi:.3f}]"


def track_filter(key: str | None) -> str:
    """AudioTrack.key -> a filter for that track; "" for the default/only track.

    Keys look like ``"es.dubbed"`` or ``"en-US.descriptive"``. ``"main"`` (or
    no choice) needs no filter: yt-dlp already ranks the original track first.
    """
    if not key or key == "main":
        return ""
    lang, _, kind = key.rpartition(".")
    try:
        kind_filter = _KIND_FILTER[TrackKind(kind)]
    except ValueError:
        kind_filter = ""
    lang_filter = f"[language={_quote(lang)}]" if lang and lang != "None" else ""
    return lang_filter + kind_filter


def _language_only(key: str | None) -> str:
    lang = (key or "").rpartition(".")[0]
    return f"[language={_quote(lang)}]" if lang and lang != "None" else ""


def _wants_opus(spec: JobSpec) -> bool:
    if spec.mode is DownloadMode.AUDIO_ONLY:
        return spec.audio_output is AudioOutput.OPUS
    return spec.container is Container.WEBM


def _wants_aac(spec: JobSpec) -> bool:
    if spec.mode is DownloadMode.AUDIO_ONLY:
        return spec.audio_output in (AudioOutput.M4A,)
    if spec.container is Container.MP4:
        return True
    # "Plays everywhere" (D7): AUTO output is MP4 unless a WebM-only codec is forced.
    return spec.container is Container.AUTO and spec.codec in (
        CodecChoice.AUTO,
        CodecChoice.H264,
        CodecChoice.HEVC,
    )


def _audio_alternatives(spec: JobSpec) -> list[str]:
    track = track_filter(spec.audio_track)
    lang = _language_only(spec.audio_track)
    if _wants_aac(spec):
        codec = _AAC
    elif _wants_opus(spec):
        codec = _OPUS
    else:
        codec = ""
    return _alternatives(
        f"ba{track}{codec}{_NO_DRC}",
        f"ba{track}{_NO_DRC}",
        f"ba{track}",
        f"ba{lang}{_NO_DRC}",
        f"ba{_NO_DRC}",
        "ba",
    )


def _video_alternatives(spec: JobSpec) -> list[str]:
    codec = _CODEC_FILTER.get(spec.codec, "")
    if not codec and spec.container is Container.WEBM:
        codec = _WEBM_VIDEO
    aspect = aspect_filter(spec.aspect) if spec.aspect else ""
    return _alternatives(f"bv{codec}{aspect}", f"bv{codec}", f"bv{aspect}", "bv")


def _format_sort(spec: JobSpec) -> tuple[str, ...]:
    sort: list[str] = []
    if spec.mode is not DownloadMode.AUDIO_ONLY:
        sort.append(f"res:{spec.max_resolution}" if spec.max_resolution else "res")
        # SDR before fps: some videos have 60 fps at a resolution only in HDR,
        # and an HDR file looks washed out on most players (D7).
        sort.append("hdr" if spec.prefer_hdr else "hdr:sdr")
        sort.append(f"fps:{spec.max_fps}" if spec.max_fps else "fps")
        if spec.codec is CodecChoice.AUTO and spec.container is not Container.WEBM:
            # At equal resolution: H.264 > VP9 > AV1, so 1080p and below is
            # H.264 (plays everywhere) and only higher resolutions use VP9/AV1.
            sort.append("+vcodec:avc")
    if spec.max_abr:
        sort.append(f"abr:{spec.max_abr}")
    # Direct HTTPS over HLS at equal resolution/codec: one file that resumes
    # cleanly after a pause or restart (D9), instead of hundreds of fragments.
    sort.append("proto")
    return tuple(sort)


def build_selection(spec: JobSpec) -> Selection:
    """The yt-dlp format choice for *spec*. Pure: depends on the spec only."""
    if spec.mode is DownloadMode.AUDIO_ONLY:
        fmt = "/".join([*_audio_alternatives(spec), "b"])
    elif spec.mode is DownloadMode.VIDEO_ONLY:
        fmt = "/".join(_video_alternatives(spec))
    else:
        audio = "(" + "/".join(_audio_alternatives(spec)) + ")"
        fmt = "/".join([*(f"{v}+{audio}" for v in _video_alternatives(spec)), "b"])
    return Selection(fmt, _format_sort(spec))


def choose_formats(info: Mapping[str, Any], selection: Selection) -> list[dict[str, Any]]:
    """The format dict(s) yt-dlp would download for *selection*, without
    downloading anything. Used for the summary line (output.describe)."""
    opts = {"quiet": True, "no_warnings": True, "simulate": True, "logger": _QuietLogger()}
    opts |= selection.ytdlp_options()
    with ytdlp_runtime.in_use():
        import yt_dlp

        with yt_dlp.YoutubeDL(opts) as ydl:  # type: ignore[arg-type]
            result = ydl.process_video_result(copy.deepcopy(dict(info)), download=False)
    return list(result.get("requested_formats") or [result])


class _QuietLogger:
    def debug(self, msg: str) -> None: ...
    def info(self, msg: str) -> None: ...
    def warning(self, msg: str) -> None: ...
    def error(self, msg: str) -> None: ...
