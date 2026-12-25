"""Subtitles end to end (M4.2): fetch the chosen tracks, then embed them or save them as files.

This runs as one postprocessor after the conversion step, instead of yt-dlp's
own subtitle options, for three reasons:

* yt-dlp fails the whole job when a subtitle can't be downloaded, and YouTube
  often rate-limits caption requests (HTTP 429). Here a missing subtitle is a
  warning and the video is kept.
* Clips: yt-dlp cuts the video but leaves the subtitles full length. Cues are
  trimmed and shifted to the clip here (ffmpeg's input seeking can't do this
  for subtitle files).
* Language tags: YouTube codes like ``en-orig`` or ``pt-BR`` aren't valid in
  MP4/MKV, so each track gets its ISO 639-2 code (``eng``) and a readable
  title ("English (auto-generated)").

Tracks are always fetched as WebVTT (YouTube offers it for every track), then
ffmpeg turns them into mov_text (MP4), SubRip (MKV), WebVTT (WebM) or a
separate .srt/.vtt file.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
from yt_dlp.utils import ISO639Utils, PostProcessingError, prepend_extension

from getthatvid.core.jobspec import ClipRange, DownloadMode, JobSpec, SubtitleFormat
from getthatvid.core.options import SubtitleKind, SubtitleTrack, _build_subtitles

log = logging.getLogger(__name__)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_FETCH_TRIES = 3
_FETCH_BACKOFF_S = (2.0, 5.0)  # between tries; YouTube answers 429 to quick repeats

# The subtitle codec each container takes when embedding.
EMBED_CODECS = {"mp4": "mov_text", "mkv": "srt", "webm": "webvtt"}


# --- what to do -----------------------------------------------------------------------


def subtitle_mode(spec: JobSpec) -> str | None:
    """``"embed"``, ``"files"`` or None (no subtitles chosen).

    Audio-only files can't carry subtitles, so those jobs always save them as
    separate files, whatever the embed setting says.
    """
    if not spec.subtitles:
        return None
    if spec.embed_subtitles and spec.mode is not DownloadMode.AUDIO_ONLY:
        return "embed"
    return "files"


def iso639_2(lang: str) -> str:
    """``"en-orig"`` / ``"pt-BR"`` -> ``"eng"`` / ``"por"``; ``"und"`` when unknown."""
    base = lang.split("-")[0].lower()
    if len(base) == 2:
        return ISO639Utils.short2long(base) or "und"
    if len(base) == 3 and base.isalpha():
        return base
    return "und"


@dataclass(frozen=True)
class PickedSubtitle:
    key: str  # SubtitleTrack.key, e.g. "auto:en-orig"
    file_lang: str  # used in the file name: "Title [id].<file_lang>.srt"
    language: str  # ISO 639-2 tag for the embedded stream
    title: str  # shown in players' subtitle menus
    url: str | None
    data: str | None  # some extractors give the text inline


def _vtt_entry(formats: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    return next(
        (f for f in formats if f.get("ext") == "vtt" and (f.get("url") or f.get("data"))), None
    )


def pick_subtitles(
    info: Mapping[str, Any], keys: Iterable[str]
) -> tuple[list[PickedSubtitle], list[str]]:
    """The WebVTT source of each chosen track, and the keys that can't be had.

    File names stay unique: a manual track keeps its plain code (``en``), and
    an auto-generated one in the same language becomes ``en-auto``.
    """
    tracks: dict[str, SubtitleTrack] = {t.key: t for t in _build_subtitles(dict(info))[0]}
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}
    picked: list[PickedSubtitle] = []
    missing: list[str] = []
    used: set[str] = set()
    for key in keys:
        kind, _, lang = key.partition(":")
        source = manual if kind == SubtitleKind.MANUAL else auto
        entry = _vtt_entry(source.get(lang) or [])
        track = tracks.get(key)
        if entry is None or track is None:
            missing.append(key)
            continue
        file_lang = lang.removesuffix("-orig")
        if kind != SubtitleKind.MANUAL and (file_lang in used or file_lang in manual):
            file_lang = f"{file_lang}-auto"
        n = 2
        base = file_lang
        while file_lang in used:
            file_lang = f"{base}-{n}"
            n += 1
        used.add(file_lang)
        picked.append(
            PickedSubtitle(
                key, file_lang, iso639_2(lang), track.label, entry.get("url"), entry.get("data")
            )
        )
    return picked, missing


# --- trimming WebVTT to a clip ----------------------------------------------------------

_TIMING = re.compile(
    r"^\s*((?:\d+:)?\d{1,2}:\d{2}\.\d{3})\s+-->\s+((?:\d+:)?\d{1,2}:\d{2}\.\d{3})(.*)$"
)
_INLINE_TIME = re.compile(r"<(?:\d+:)?\d{1,2}:\d{2}\.\d{3}>")


def _seconds(stamp: str) -> float:
    parts = [float(p) for p in stamp.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def _stamp(seconds: float) -> str:
    ms = round(max(seconds, 0.0) * 1000)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def clip_vtt(text: str, clip: ClipRange) -> str:
    """Keep the cues that overlap *clip*, cut to it and moved so the clip starts at 0."""
    blocks = re.split(r"\r?\n\r?\n", text.replace("﻿", "", 1))
    out: list[str] = []
    for block in blocks:
        lines = block.splitlines()
        timing = next((i for i, ln in enumerate(lines) if _TIMING.match(ln)), None)
        if timing is None:
            # Header, STYLE and REGION blocks stay; NOTE blocks and cue-less junk go.
            if lines and (lines[0].startswith(("WEBVTT", "STYLE", "REGION"))):
                out.append(block)
            continue
        m = _TIMING.match(lines[timing])
        assert m is not None
        start, end = _seconds(m.group(1)), _seconds(m.group(2))
        if end <= clip.start or start >= clip.end:
            continue
        new_start = max(start, clip.start) - clip.start
        new_end = min(end, clip.end) - clip.start
        # Karaoke-style inline times (<00:00:01.000>) in auto captions would point
        # at the old timeline; they only drive word highlighting, so drop them.
        body = [_INLINE_TIME.sub("", ln) for ln in lines[timing + 1 :]]
        out.append(
            "\n".join(
                [*lines[:timing], f"{_stamp(new_start)} --> {_stamp(new_end)}{m.group(3)}", *body]
            )
        )
    if not out or not out[0].startswith("WEBVTT"):
        out.insert(0, "WEBVTT")
    return "\n\n".join(out) + "\n"


# --- the postprocessor ------------------------------------------------------------------


SAVED_KEY = "getthatvid_subtitle_files"  # in the info dict: the separate files written


class SubtitlesPP(FFmpegPostProcessor):
    """Fetch the job's subtitles, then embed them or write them next to the file.
    Separate files are listed in ``info[SAVED_KEY]``, so the worker can report them."""

    def __init__(self, downloader: Any = None, spec: JobSpec | None = None) -> None:
        super().__init__(downloader)
        if spec is None:
            raise ValueError("SubtitlesPP needs a JobSpec")
        self.spec = spec

    # -- fetching

    def _fetch(self, sub: PickedSubtitle) -> str:
        if sub.data is not None:
            return sub.data
        from yt_dlp.networking import Request

        assert sub.url is not None
        last: Exception | None = None
        for attempt in range(_FETCH_TRIES):
            try:
                with self._downloader.urlopen(Request(sub.url)) as resp:
                    return resp.read().decode("utf-8", errors="replace")
            except Exception as exc:  # network errors, HTTP 429 and friends
                last = exc
                if attempt < len(_FETCH_BACKOFF_S):
                    time.sleep(_FETCH_BACKOFF_S[attempt])
        raise PostProcessingError(str(last))

    def _download(
        self, video: Path, picked: list[PickedSubtitle]
    ) -> list[tuple[PickedSubtitle, Path]]:
        got: list[tuple[PickedSubtitle, Path]] = []
        for sub in picked:
            try:
                text = self._fetch(sub)
            except PostProcessingError as exc:
                self.report_warning(f"{sub.title} subtitles couldn't be downloaded: {exc}")
                continue
            if self.spec.clip is not None:
                text = clip_vtt(text, self.spec.clip)
            path = video.with_name(f"{video.stem}.{sub.file_lang}.__sub__.vtt")
            path.write_text(text, encoding="utf-8", newline="")
            got.append((sub, path))
        return got

    # -- ffmpeg

    def _ffmpeg(self, args: list[str]) -> None:
        cmd = [self.executable, "-y", "-hide_banner", "-loglevel", "error", "-nostdin", *args]
        self.write_debug("SubtitlesPP command: " + subprocess.list2cmdline(cmd))
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=_NO_WINDOW, check=False,
            )  # fmt: skip
        except OSError as exc:
            raise PostProcessingError(f"Could not run ffmpeg: {exc}") from exc
        if proc.returncode != 0:
            tail = "\n".join(proc.stderr.strip().splitlines()[-5:])
            raise PostProcessingError(f"ffmpeg failed (exit code {proc.returncode}): {tail}")

    def _save_files(self, video: Path, got: list[tuple[PickedSubtitle, Path]]) -> list[Path]:
        ext = self.spec.subtitle_format.value
        saved = []
        for sub, src in got:
            dst = video.with_name(f"{video.stem}.{sub.file_lang}.{ext}")
            try:
                if self.spec.subtitle_format is SubtitleFormat.VTT and self.spec.clip is None:
                    src.replace(dst)  # already WebVTT; keep YouTube's file as is
                else:
                    self._ffmpeg(["-i", str(src), "-f", ext, str(dst)])
                    src.unlink(missing_ok=True)
            except (OSError, PostProcessingError) as exc:
                self.report_warning(f"{sub.title} subtitles couldn't be saved: {exc}")
                continue
            saved.append(dst)
        return saved

    def _embed(self, video: Path, got: list[tuple[PickedSubtitle, Path]]) -> None:
        container = video.suffix.lstrip(".").lower()
        codec = EMBED_CODECS.get(container)
        if codec is None:
            raise PostProcessingError(f"{container.upper()} files can't hold subtitles")
        streams = self.get_metadata_object(str(video)).get("streams") or []
        existing = sum(1 for s in streams if s.get("codec_type") == "subtitle")
        args = ["-i", str(video)]
        for _, path in got:
            args += ["-i", str(path)]
        args += ["-map", "0", *(a for i in range(len(got)) for a in ("-map", f"{i + 1}:0"))]
        args += ["-c", "copy", "-c:s", codec]
        for i, (sub, _) in enumerate(got, start=existing):
            args += [f"-metadata:s:s:{i}", f"language={sub.language}",
                     f"-metadata:s:s:{i}", f"title={sub.title}",
                     f"-metadata:s:s:{i}", f"handler_name={sub.title}"]  # fmt: skip
        tmp = Path(prepend_extension(str(video), "temp"))
        try:
            self._ffmpeg([*args, str(tmp)])
        except PostProcessingError:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(video)

    # -- run

    def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        mode = subtitle_mode(self.spec)
        if mode is None:
            return [], info
        video = Path(info["filepath"])
        picked, missing = pick_subtitles(info, self.spec.subtitles)
        for key in missing:
            self.report_warning(f"Subtitles {key} aren't available for this video")
        got = self._download(video, picked)
        if not got:
            return [], info

        if mode == "embed":
            self.to_screen(f"Embedding {len(got)} subtitle track(s)")
            try:
                self._embed(video, got)
            except PostProcessingError as exc:
                self.report_warning(
                    f"Subtitles couldn't be embedded, so they were saved as files: {exc}"
                )
                info[SAVED_KEY] = [str(f) for f in self._save_files(video, got)]
            else:
                for _, path in got:
                    path.unlink(missing_ok=True)
            return [], info

        info[SAVED_KEY] = [str(f) for f in self._save_files(video, got)]
        return [], info
