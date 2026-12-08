"""The conversion step: a yt-dlp postprocessor that applies output.py's rules.

It runs after yt-dlp has merged video and audio. It asks ffprobe what is
actually in the file (not what yt-dlp guessed), converts only what the target
container needs, writes to a temporary file and swaps it in at the end, so a
failed conversion never leaves a half-written file under the real name.
"""

from __future__ import annotations

import functools
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from yt_dlp.postprocessor.embedthumbnail import EmbedThumbnailPP
from yt_dlp.postprocessor.ffmpeg import (
    FFmpegMetadataPP,
    FFmpegPostProcessor,
    FFmpegThumbnailsConvertorPP,
)
from yt_dlp.utils import PostProcessingError, prepend_extension

from getthatvid.core.jobspec import DownloadMode, JobSpec
from getthatvid.core.output import (
    ConversionPlan,
    Encoder,
    VideoCodec,
    audio_postprocessor,
    embed_plan,
    merge_format,
    pick_encoder,
    plan_conversion,
    required_video_codec,
    target_container,
)
from getthatvid.core.subtitles import SubtitlesPP, subtitle_mode

log = logging.getLogger(__name__)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_TEST_TIMEOUT = 20  # seconds; a working GPU encoder finishes in well under 1


@functools.cache
def _listed_encoders(ffmpeg: str) -> frozenset[str]:
    try:
        out = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_TEST_TIMEOUT,
            creationflags=_NO_WINDOW,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)  # fmt: skip


@functools.cache
def encoder_works(ffmpeg: str, encoder: Encoder) -> bool:
    """Whether *encoder* is in this ffmpeg and, for GPU encoders, whether the
    GPU is really there: a build lists h264_nvenc even on a PC without NVIDIA."""
    if encoder.name not in _listed_encoders(ffmpeg):
        return False
    if not encoder.hardware:
        return True
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.2",
        "-c:v", encoder.name, *encoder.args, "-f", "null", "-",
    ]  # fmt: skip
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=_TEST_TIMEOUT, creationflags=_NO_WINDOW, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if proc.returncode != 0:
        log.debug("Encoder %s unusable: %s", encoder.name, proc.stderr[-300:])
    return proc.returncode == 0


def best_encoder(ffmpeg: str, codec: VideoCodec) -> Encoder:
    return pick_encoder(codec, lambda e: encoder_works(ffmpeg, e))


def _stderr_tail(text: str, lines: int = 8) -> str:
    kept = [ln for ln in text.strip().splitlines() if ln.strip()]
    return "\n".join(kept[-lines:]) if kept else "(ffmpeg printed nothing)"


class EnsureOutputPP(FFmpegPostProcessor):
    """Make the downloaded file match the JobSpec's container and codec."""

    def __init__(self, downloader: Any = None, spec: JobSpec | None = None) -> None:
        super().__init__(downloader)
        if spec is None:
            raise ValueError("EnsureOutputPP needs a JobSpec")
        self.spec = spec
        self.last_plan: ConversionPlan | None = None

    def _encoder_for(self, codec: VideoCodec) -> Encoder:
        encoder = best_encoder(self.executable, codec)
        self.to_screen(f"Re-encoding video to {codec.value} with {encoder.name}")
        return encoder

    def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        container = target_container(self.spec)
        if container is None:  # audio-only: FFmpegExtractAudio's job
            return [], info
        src = Path(info["filepath"])
        streams = self.get_metadata_object(str(src)).get("streams") or []
        plan = plan_conversion(
            streams, src.suffix, container, required_video_codec(self.spec), self._encoder_for
        )
        self.last_plan = plan
        if not plan.needed:
            self.to_screen(f"Already {container.upper()} with the right codecs; nothing to do")
            return [], info

        final = src.with_suffix(f".{container}")
        tmp = src.with_name(f"{src.stem}.__conv__.{container}")
        cmd = [self.executable, "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
               "-i", str(src), *plan.args, str(tmp)]  # fmt: skip
        self.write_debug("EnsureOutputPP command: " + subprocess.list2cmdline(cmd))
        self.to_screen(f"Converting to {container.upper()}: {', '.join(plan.notes) or 'remux'}")
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=_NO_WINDOW, check=False,
            )  # fmt: skip
        except OSError as exc:
            raise PostProcessingError(f"Could not run ffmpeg: {exc}") from exc
        if proc.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise PostProcessingError(
                f"ffmpeg failed to convert to {container.upper()} "
                f"(exit code {proc.returncode}):\n{_stderr_tail(proc.stderr)}"
            )

        if final != src:
            src.unlink()
        tmp.replace(final)
        info["filepath"] = str(final)
        info["ext"] = container
        return [], info


# --- extras: cover art, tags and chapters (M4.1) --------------------------------------


class _Optional:
    """Mixin for the cosmetic steps: if one fails, the download is still good,
    so it becomes a warning instead of a failed job. Its temp file and the
    downloaded cover image are cleaned up."""

    WHAT = "This step"

    def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        try:
            return super().run(info)  # type: ignore[misc]
        except Exception as exc:  # a cover or tag problem must not lose the video
            self.report_warning(f"{self.WHAT} was skipped: {exc}")  # type: ignore[attr-defined]
            if path := info.get("filepath"):
                Path(prepend_extension(path, "temp")).unlink(missing_ok=True)
            return _cover_files(info), info


def _cover_files(info: dict[str, Any]) -> list[str]:
    return [t["filepath"] for t in info.get("thumbnails") or [] if t.get("filepath")]


class CoverToJpgPP(_Optional, FFmpegThumbnailsConvertorPP):
    """YouTube's WebP thumbnails become JPG (runs before the download): JPG
    covers show up everywhere, including Explorer and older players."""

    WHAT = "Converting the thumbnail"

    def __init__(self, downloader: Any = None) -> None:
        super().__init__(downloader, format="jpg")


class FileTagsPP(_Optional, FFmpegMetadataPP):
    """Title, channel, date and description tags, and the chapter list."""

    WHAT = "Adding title, channel and chapters"

    def __init__(self, downloader: Any, *, metadata: bool, chapters: bool) -> None:
        super().__init__(
            downloader, add_metadata=metadata, add_chapters=chapters, add_infojson=False
        )


class CoverArtPP(_Optional, EmbedThumbnailPP):
    """The thumbnail as cover art; the image file is deleted afterwards."""

    WHAT = "Adding the cover image"


def ytdlp_output_options(spec: JobSpec) -> dict[str, Any]:
    """The yt-dlp options for the output side of *spec* (merging, audio extraction,
    fetching the thumbnail).

    The postprocessors that need the JobSpec or must run in a fixed order are
    added with ``YoutubeDL.add_post_processor`` (see postprocessors()).
    """
    opts: dict[str, Any] = {}
    if (fmt := merge_format(spec)) is not None and spec.mode is DownloadMode.VIDEO:
        opts["merge_output_format"] = fmt
    if (pp := audio_postprocessor(spec)) is not None:
        opts["postprocessors"] = [pp]
    if embed_plan(spec).thumbnail:
        opts["writethumbnail"] = True
    return opts


def postprocessors(spec: JobSpec, downloader: Any) -> list[tuple[FFmpegPostProcessor, str]]:
    """``(postprocessor, when)`` pairs to add, in this order.

    yt-dlp runs the ones from the options first (FFmpegExtractAudio for
    audio-only jobs), then these. The order matters: the conversion step can
    change the container, so subtitles, tags, chapters and the cover come
    after it (in the same order as yt-dlp's own command line). The thumbnail is turned into
    a JPG before the download starts.
    """
    plan = embed_plan(spec)
    pps: list[tuple[FFmpegPostProcessor, str]] = []
    if plan.thumbnail:
        pps.append((CoverToJpgPP(downloader), "before_dl"))
    if spec.mode is not DownloadMode.AUDIO_ONLY:
        pps.append((EnsureOutputPP(downloader, spec), "post_process"))
    if subtitle_mode(spec) is not None:
        pps.append((SubtitlesPP(downloader, spec), "post_process"))
    if plan.tags:
        pps.append(
            (FileTagsPP(downloader, metadata=plan.metadata, chapters=plan.chapters), "post_process")
        )
    if plan.thumbnail:
        pps.append((CoverArtPP(downloader), "post_process"))
    return pps
