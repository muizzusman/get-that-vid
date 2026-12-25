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

Live streams (M4.4): an upcoming stream or premiere reports ``waiting`` (``eta``
is the seconds until it's due to start) until it starts. A live download
reports ``recording`` with ``elapsed`` seconds and no percentage. Writing
"stop" to stdin ends a recording the way Ctrl+C does in yt-dlp: the part
recorded so far is finished into a normal file and reported with ``done``.

Cancelling or pausing = killing the process (worker_client.py kills its whole
process tree, ffmpeg included). yt-dlp keeps ``.part`` files and resumes them
on the next run (``continuedl``), so pause/resume across restarts works.

Only the event writer touches the real stdout. Everything else that prints
(yt-dlp, ffmpeg, stray ``print``) goes to stderr, so it can't corrupt the stream.
No Qt here.
"""

from __future__ import annotations

import contextlib
import faulthandler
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
    WAITING = "waiting"  # an upcoming stream or premiere that hasn't started
    RECORDING = "recording"  # a live stream, from now or from its start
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
        self.phase: Phase | None = None  # the newest phase reported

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
        self.phase = phase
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
        self.events.emit("log", level=self._level(msg, "warning"), message=_clean(msg))

    def error(self, msg: str) -> None:
        self.events.emit("log", level=self._level(msg, "error"), message=_clean(msg))

    @staticmethod
    def _level(msg: str, level: str) -> str:
        # "This live event will begin in …" is expected while waiting (M4.4); if
        # the job doesn't wait, the error event still reports it.
        return "info" if _not_started_text(msg) else level


def _clean(msg: str) -> str:
    from getthatvid.core.probe import clean_message

    return clean_message(Exception(msg))


# --- hooks -> phases ---------------------------------------------------------------


def _has(codec: Any) -> bool:
    return bool(codec) and codec != "none"


def download_phase(d: dict[str, Any]) -> Phase:
    """Which stream a yt-dlp progress hook call is about."""
    info = d.get("info_dict") or {}
    if info.get("is_live"):
        return Phase.RECORDING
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
    if (d.get("info_dict") or {}).get("is_live"):
        # A live stream has no end: no percentage, and "eta" carries the time recorded.
        elapsed = d.get("elapsed")
        return {"pct": None, "bytes": done, "total": None, "speed": d.get("speed"),
                "eta": round(elapsed, 1) if elapsed is not None else None}  # fmt: skip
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
        if download_phase(d) is Phase.RECORDING:
            return  # LiveTicker reports recordings: one source, all streams counted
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
    if spec.live_from_start:
        opts["live_from_start"] = True
    if spec.clip is not None:
        from yt_dlp.utils import download_range_func

        opts["download_ranges"] = download_range_func(None, [(spec.clip.start, spec.clip.end)])
    return opts


def _final_files(result: dict[str, Any]) -> list[str]:
    """What the job made: the video or audio file first, then separate subtitle files."""
    from getthatvid.core.subtitles import SAVED_KEY

    done = result.get("requested_downloads") or []
    files = [d["filepath"] for d in done if d.get("filepath")]
    if not files and result.get("filepath"):
        files = [result["filepath"]]
    if files:  # subtitles alone aren't a finished download
        files += [f for d in done or [result] for f in d.get(SAVED_KEY) or []]
    return [str(Path(f).resolve()) for f in files]


def run_job(job: WorkerJob, events: EventWriter) -> int:
    """Download *job*, reporting through *events*. Returns the exit code."""
    from getthatvid.core.cookies import youtube_dl
    from getthatvid.core.postprocess import postprocessors

    track_ffmpeg()
    events.emit("start", protocol=PROTOCOL_VERSION, pid=os.getpid(), video_id=job.spec.video_id)
    try:
        with youtube_dl(build_ytdlp_options(job, events)) as ydl:
            if not job.spec.skip_space_check:
                from getthatvid.core.diskspace import make_space_pp

                clip = job.spec.clip
                space = make_space_pp(job.output.stem_path.parent, job.output.relative[-1],
                                      (clip.start, clip.end) if clip else None)  # fmt: skip
                ydl.add_post_processor(space, when="before_dl")
            for pp, when in postprocessors(job.spec, ydl):
                pp._progress_hooks = []  # add_post_processor registers ydl's hooks again
                ydl.add_post_processor(pp, when=when)
            if job.info is None:
                events.progress(Phase.PROBING, force=True, pct=None)
                info = extract_waiting(ydl, job.spec, events)
            else:
                info = dict(job.info)
            ticker = LiveTicker(events, job.output).start() if _is_live(info) else None
            try:
                result = ydl.process_ie_result(info, download=True)
            finally:
                if ticker is not None:
                    ticker.stop()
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


# --- live recording ------------------------------------------------------------------

LIVE_TICK_S = 1.0


class LiveTicker:
    """Reports ``recording`` once a second while a live stream downloads.

    YouTube's live streams go through yt-dlp's ffmpeg downloader, which calls
    no progress hooks until it ends, so the time recorded and the size of the
    growing file are reported from here. It stops on its own once a later
    phase (merging, converting…) is reported.
    """

    def __init__(self, events: EventWriter, output: OutputName,
                 clock: Callable[[], float] = time.monotonic) -> None:  # fmt: skip
        self.events, self.output, self.clock = events, output, clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.started = clock()

    def _bytes(self) -> int | None:
        from getthatvid.core.diskspace import partial_bytes

        return partial_bytes(self.output.stem_path.parent, self.output.relative[-1])

    def tick(self) -> bool:
        """Report once; False when a later phase has taken over."""
        if self.events.phase not in (None, Phase.PROBING, Phase.WAITING, Phase.RECORDING):
            return False
        elapsed = round(self.clock() - self.started, 1)
        self.events.progress(Phase.RECORDING, force=True, pct=None, bytes=self._bytes(),
                             total=None, speed=None, eta=elapsed)  # fmt: skip
        return True

    def _run(self) -> None:
        while self.tick() and not self._stop.wait(LIVE_TICK_S):
            pass

    def start(self) -> LiveTicker:
        self._thread = threading.Thread(target=self._run, name="live-ticker", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()


_FFMPEG_PROCS: list[Any] = []  # ffmpeg processes yt-dlp's ffmpeg downloader started


def track_ffmpeg() -> None:
    """Remember the ffmpeg processes yt-dlp's ffmpeg downloader starts.

    A live stream recorded through ffmpeg leaves the main thread blocked in
    ``proc.wait()``, where Ctrl+C can't reach it on Windows. "stop" therefore
    also sends ffmpeg its own quit key ("q"), so it closes the file properly.
    """
    import yt_dlp.downloader.external as external

    base = external.Popen
    if getattr(base, "_getthatvid_tracked", False):
        return

    class TrackedPopen(base):  # type: ignore[misc, valid-type]
        _getthatvid_tracked = True

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            _FFMPEG_PROCS.append(self)

    external.Popen = TrackedPopen  # type: ignore[misc]


def stop_recording() -> None:
    """End a live recording the way Ctrl+C does, keeping what was recorded."""
    import _thread

    _thread.interrupt_main()
    for proc in list(_FFMPEG_PROCS):
        if proc.poll() is None and proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.write(b"q")
                proc.stdin.flush()


# --- upcoming streams and premieres ---------------------------------------------------

WAIT_MIN_S = 15  # never ask YouTube more often than this
WAIT_MAX_S = 300  # look again at least this often: start times move


def _is_live(info: dict[str, Any]) -> bool:
    return bool(info.get("is_live")) or info.get("live_status") == "is_live"


def wait_seconds(release_timestamp: float | None, now: float) -> float:
    """How long to sleep before looking again."""
    if release_timestamp is None:
        return 60.0
    return float(min(max(release_timestamp - now, WAIT_MIN_S), WAIT_MAX_S))


def _not_started_text(msg: str) -> bool:
    from getthatvid.core.errors import ErrorCode, classify

    return classify(msg).code is ErrorCode.LIVE_NOT_STARTED


def _not_started(exc: BaseException) -> bool:
    from getthatvid.core.errors import ErrorCode, classify

    return classify(exc).code is ErrorCode.LIVE_NOT_STARTED


def _release_time(ydl: Any, url: str) -> float | None:
    """The scheduled start, read with YouTube's "not started yet" error turned off."""
    ydl.params["ignore_no_formats_error"] = True
    try:
        info = ydl.extract_info(url, download=False, process=False)
    except Exception:
        return None
    finally:
        ydl.params.pop("ignore_no_formats_error", None)
    ts = (info or {}).get("release_timestamp")
    return float(ts) if isinstance(ts, int | float) else None


def extract_waiting(
    ydl: Any,
    spec: JobSpec,
    events: EventWriter,
    *,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Extract the video; for an upcoming stream, wait until it has started.

    YouTube says "This live event will begin in …" (or "Premieres in …") until
    then. The ``ignore_no_formats_error`` switch that would let yt-dlp wait by
    itself also hides real errors (private, age-restricted), so it's only used
    to read the start time once we know the stream just hasn't started.
    """
    while True:
        try:
            return ydl.extract_info(spec.url, download=False, process=False)
        except Exception as exc:
            if not (spec.wait_for_start and _not_started(exc)):
                raise
        starts = _release_time(ydl, spec.url)
        now = clock()
        pause = wait_seconds(starts, now)
        left = None if starts is None else max(0.0, round(starts - now))
        events.progress(Phase.WAITING, force=True, pct=None, eta=left)
        sleep(pause)


def error_info(exc: BaseException) -> dict[str, Any]:
    """The ``error`` event payload: errors.ErrorInfo plus the exception type."""
    from getthatvid.core.errors import classify

    detail = "".join(traceback.format_exception(exc))[-4000:]
    return classify(exc, detail=detail).to_dict() | {"type": type(exc).__name__}


# --- process entry -----------------------------------------------------------------


def _watch_stdin(events: EventWriter) -> None:
    """Exit when the parent closes our stdin or writes "cancel": a polite stop
    that also happens if the app dies. ffmpeg children are in the parent's job
    object, so they're killed with it.

    "stop" ends a live recording instead: it interrupts the main thread like
    Ctrl+C, and yt-dlp then finishes what was recorded into a normal file.
    """
    try:
        for line in sys.stdin:
            command = line.strip()
            if command == "stop":
                stop_recording()
                continue
            if command == "cancel":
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
    # A hard crash's stack goes to stderr, whose last lines become the error
    # detail the scheduler logs (M5.1).
    with contextlib.suppress(OSError, ValueError, RuntimeError):
        faulthandler.enable(file=sys.stderr, all_threads=True)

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
