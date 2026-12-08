"""The download worker: one process per download (sweep_01.md M1.8, fixes F09).

The app starts ``getthatvid --worker <job.json>`` for each download and reads
JSON lines from its stdout::

    {"event": "start", "protocol": 1, "pid": 1234, "video_id": "..."}
    {"event": "progress", "phase": "downloading_video", "pct": 41.2,
     "bytes": 1234567, "total": 3000000, "speed": 2.1e6, "eta": 1}
    {"event": "log", "level": "warning", "message": "..."}
    {"event": "done", "files": ["C:\\\\Users\\\\...\\\\Title [id].mp4"], "channel": "..."}
    {"event": "error", "error": {"code": "PRIVATE", "title": "...", "explanation": "...",
                                 "action": "use_cookies", "retryable": false, ...}}

Cancelling or pausing = killing the process (worker_client.py kills its whole
process tree, ffmpeg included). yt-dlp keeps ``.part`` files and resumes them
on the next run (``continuedl``), so pause/resume across restarts works.

Only the event writer touches the real stdout. Everything else that prints
(yt-dlp, ffmpeg, stray ``print``) goes to stderr, so it can't corrupt the stream.
No Qt here.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import IO, Any

from getthatvid.config import CollisionPolicy
from getthatvid.core.filenames import OutputName
from getthatvid.core.jobspec import JobSpec

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
PROGRESS_INTERVAL_S = 0.25  # at most 4 progress events a second per phase
SOCKET_TIMEOUT_S = 20

EXIT_DONE, EXIT_ERROR, EXIT_BAD_JOB, EXIT_CANCELLED = 0, 1, 2, 3


class Phase(StrEnum):
    PROBING = "probing"
    DOWNLOADING_VIDEO = "downloading_video"
    DOWNLOADING_AUDIO = "downloading_audio"
    MERGING = "merging"
    CONVERTING = "converting"
    EMBEDDING = "embedding"
    DONE = "done"


# yt-dlp postprocessor keys (class name without "PP") -> phase.
_PP_PHASES = {
    "Merger": Phase.MERGING,
    "FFmpegMerger": Phase.MERGING,
    "EnsureOutput": Phase.CONVERTING,
    "FFmpegExtractAudio": Phase.CONVERTING,
    "FFmpegVideoConvertor": Phase.CONVERTING,
    "FFmpegVideoRemuxer": Phase.CONVERTING,
    "FFmpegEmbedSubtitle": Phase.EMBEDDING,
    "EmbedSubtitle": Phase.EMBEDDING,
    "EmbedThumbnail": Phase.EMBEDDING,
    "FFmpegMetadata": Phase.EMBEDDING,
    "FileTags": Phase.EMBEDDING,
    "Subtitles": Phase.EMBEDDING,
    "CoverArt": Phase.EMBEDDING,
    # CoverToJpg runs before the download, so it has no phase of its own.
}


# --- the job file ------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerJob:
    """Everything a worker needs, written to a JSON file by the scheduler.

    ``output`` is already collision-resolved (filenames.resolve_collision), so a
    rerun after a pause gets the same name and resumes its ``.part`` files.
    ``ytdlp_options`` holds JSON-safe base options: ``ffmpeg_location``,
    ``js_runtimes``, cookies, rate limit. ``info`` is an optional pre-probed info
    dict; without it the worker probes first (normal case, since YouTube's
    stream URLs expire after a few hours).
    """

    spec: JobSpec
    output: OutputName
    policy: CollisionPolicy = CollisionPolicy.RENAME
    ytdlp_options: dict[str, Any] = field(default_factory=dict)
    info: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "spec": self.spec.to_dict(),
            "output": {
                "folder": str(self.output.folder),
                "relative": list(self.output.relative),
                "ext": self.output.ext,
            },
            "policy": self.policy.value,
            "ytdlp_options": self.ytdlp_options,
            "info": self.info,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkerJob:
        if data.get("protocol") != PROTOCOL_VERSION:
            raise ValueError(f"Unsupported job protocol {data.get('protocol')!r}")
        out = data["output"]
        return cls(
            spec=JobSpec.from_dict(data["spec"]),
            output=OutputName(Path(out["folder"]), tuple(out["relative"]), out.get("ext")),
            policy=CollisionPolicy(data.get("policy", CollisionPolicy.RENAME)),
            ytdlp_options=dict(data.get("ytdlp_options") or {}),
            info=data.get("info"),
        )

    def write(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def read(cls, path: Path) -> WorkerJob:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


# --- events ------------------------------------------------------------------------


class EventWriter:
    """Thread-safe JSON-lines writer with progress throttling."""

    def __init__(self, stream: IO[str], clock: Callable[[], float] = time.monotonic) -> None:
        self._stream = stream
        self._lock = threading.Lock()
        self._clock = clock
        self._last_progress: dict[str, float] = {}

    def emit(self, event: str, **fields: Any) -> None:
        line = json.dumps({"event": event, **fields}, ensure_ascii=False, default=str)
        with self._lock:
            self._stream.write(line + "\n")
            self._stream.flush()

    def progress(self, phase: Phase, *, force: bool = False, **fields: Any) -> None:
        now = self._clock()
        last = self._last_progress.get(phase)
        if not force and last is not None and now - last < PROGRESS_INTERVAL_S:
            return
        self._last_progress[phase] = now
        self.emit("progress", phase=phase.value, **fields)


class _EventLogger:
    """yt-dlp logger that turns warnings and errors into ``log`` events."""

    def __init__(self, events: EventWriter) -> None:
        self.events = events

    def debug(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def info(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)

    def warning(self, msg: str) -> None:
        self.events.emit("log", level="warning", message=_clean(msg))

    def error(self, msg: str) -> None:
        self.events.emit("log", level="error", message=_clean(msg))


def _clean(msg: str) -> str:
    from getthatvid.core.probe import clean_message

    return clean_message(Exception(msg))


# --- hooks -> phases ---------------------------------------------------------------


def _has(codec: Any) -> bool:
    return bool(codec) and codec != "none"


def download_phase(d: dict[str, Any]) -> Phase:
    """Which stream a yt-dlp progress hook call is about."""
    info = d.get("info_dict") or {}
    if _has(info.get("vcodec")):
        return Phase.DOWNLOADING_VIDEO
    if _has(info.get("acodec")):
        return Phase.DOWNLOADING_AUDIO
    return Phase.DOWNLOADING_VIDEO  # unknown codecs: say "video", the usual case


def postprocessor_phase(name: str | None) -> Phase | None:
    return _PP_PHASES.get(name or "")


def progress_fields(d: dict[str, Any]) -> dict[str, Any]:
    done = d.get("downloaded_bytes")
    total = d.get("total_bytes") or d.get("total_bytes_estimate")
    pct = round(min(100.0, done * 100 / total), 1) if done is not None and total else None
    return {
        "pct": pct,
        "bytes": done,
        "total": int(total) if total else None,
        "speed": d.get("speed"),
        "eta": d.get("eta"),
    }


# --- running a job -----------------------------------------------------------------


def build_ytdlp_options(job: WorkerJob, events: EventWriter) -> dict[str, Any]:
    from getthatvid.core.postprocess import ytdlp_output_options
    from getthatvid.core.selector import build_selection

    spec = job.spec

    def on_progress(d: dict[str, Any]) -> None:
        status = d.get("status")
        if status == "downloading":
            fields = progress_fields(d)
            if fields["pct"] != 100.0:  # the "finished" call reports 100%
                events.progress(download_phase(d), **fields)
        elif status == "finished":
            events.progress(download_phase(d), force=True, **progress_fields(d) | {"pct": 100.0})

    def on_postprocess(d: dict[str, Any]) -> None:
        phase = postprocessor_phase(d.get("postprocessor"))
        if phase is None:
            return
        if d.get("status") == "started":
            events.progress(phase, force=True, pct=None)
        elif d.get("status") == "finished":
            events.progress(phase, force=True, pct=100.0)

    opts: dict[str, Any] = {
        "socket_timeout": SOCKET_TIMEOUT_S,
        "retries": 10,
        "fragment_retries": 10,
        **job.ytdlp_options,
        **build_selection(spec).ytdlp_options(),
        **ytdlp_output_options(spec),
        **job.output.ytdlp_options(job.policy),
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "noplaylist": True,
        "continuedl": True,
        "logger": _EventLogger(events),
        "progress_hooks": [on_progress],
        "postprocessor_hooks": [on_postprocess],
    }
    if spec.clip is not None:
        from yt_dlp.utils import download_range_func

        opts["download_ranges"] = download_range_func(None, [(spec.clip.start, spec.clip.end)])
    return opts


def _final_files(result: dict[str, Any]) -> list[str]:
    files = [d["filepath"] for d in result.get("requested_downloads") or [] if d.get("filepath")]
    if not files and result.get("filepath"):
        files = [result["filepath"]]
    return [str(Path(f).resolve()) for f in files]


def run_job(job: WorkerJob, events: EventWriter) -> int:
    """Download *job*, reporting through *events*. Returns the exit code."""
    from getthatvid.core.cookies import youtube_dl
    from getthatvid.core.postprocess import postprocessors

    events.emit("start", protocol=PROTOCOL_VERSION, pid=os.getpid(), video_id=job.spec.video_id)
    try:
        with youtube_dl(build_ytdlp_options(job, events)) as ydl:
            for pp, when in postprocessors(job.spec, ydl):
                pp._progress_hooks = []  # add_post_processor registers ydl's hooks again
                ydl.add_post_processor(pp, when=when)
            if job.info is None:
                events.progress(Phase.PROBING, force=True, pct=None)
                info = ydl.extract_info(job.spec.url, download=False, process=False)
            else:
                info = dict(job.info)
            result = ydl.process_ie_result(info, download=True)
    except Exception as exc:  # report everything; the scheduler decides on retries
        events.emit("error", error=error_info(exc))
        return EXIT_ERROR

    files = _final_files(result or {})
    if not files:
        events.emit("error", error=error_info(RuntimeError("No file was produced")))
        return EXIT_ERROR
    events.progress(Phase.DONE, force=True, pct=100.0)
    result = result or {}
    events.emit("done", files=files, channel=result.get("channel") or result.get("uploader"))
    return EXIT_DONE


def error_info(exc: BaseException) -> dict[str, Any]:
    """The ``error`` event payload: errors.ErrorInfo plus the exception type."""
    from getthatvid.core.errors import classify

    detail = "".join(traceback.format_exception(exc))[-4000:]
    return classify(exc, detail=detail).to_dict() | {"type": type(exc).__name__}


# --- process entry -----------------------------------------------------------------


def _watch_stdin(events: EventWriter) -> None:
    """Exit when the parent closes our stdin or writes "cancel": a polite stop
    that also happens if the app dies. ffmpeg children are in the parent's job
    object, so they're killed with it."""
    try:
        for line in sys.stdin:
            if line.strip() == "cancel":
                break
    except (OSError, ValueError):
        pass
    events.emit("cancelled")
    os._exit(EXIT_CANCELLED)


def main(job_path: str, *, watch_stdin: bool = True) -> int:
    events_stream = sys.stdout
    # The real stdout carries events only; everything else goes to stderr.
    sys.stdout = sys.stderr
    if events_stream is None:  # windowed exe started without pipes
        return EXIT_BAD_JOB
    events_stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    events = EventWriter(events_stream)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

    try:
        job = WorkerJob.read(Path(job_path))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        events.emit("error", error=error_info(ValueError(f"Can't read the job file: {exc}")))
        return EXIT_BAD_JOB

    if watch_stdin and sys.stdin is not None:
        threading.Thread(target=_watch_stdin, args=(events,), daemon=True).start()
    try:
        return run_job(job, events)
    except KeyboardInterrupt:
        events.emit("cancelled")
        return EXIT_CANCELLED
