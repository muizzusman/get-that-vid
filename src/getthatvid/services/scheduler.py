"""The download queue engine (sweep_01.md M2.2, fixes F06, D9, D23).

The scheduler runs queued jobs from the store in queue order, at most
``parallel_downloads`` at a time, each in its own worker process
(core/worker.py). The store stays the source of truth: every state change is
written there first, so a crash loses nothing and ``start()`` turns jobs that
were left "running" into "paused".

States and the moves between them (``TRANSITIONS``)::

    queued ──start──▶ running ──▶ done
      │  ▲              │ │ │
      │  └─auto retry───┘ │ └──▶ failed ──retry──▶ queued
      │                   │
      ├──pause──▶ paused ◀┘ pause          (resume: paused ──▶ queued)
      └──cancel─▶ cancelled ◀── cancel from queued, running or paused
                      └──retry──▶ queued

* **Pause** kills the worker and keeps its ``.part`` files; resume continues
  from them (yt-dlp ``continuedl``). The job keeps its output name for that.
* **Cancel** kills the worker; ``delete_files=True`` also removes the partial
  files it left (never a finished file that was already there).
* **Automatic retry** for errors marked ``retryable`` (network, rate limit),
  with exponential backoff, up to ``max_auto_retries`` times.
* **Playlist delay (D23):** two jobs from the same playlist or channel start
  at least a random ``playlist_delay_min_s``..``max_s`` apart. Single videos
  are never delayed, and a waiting playlist job doesn't hold up the jobs
  behind it.
* **Output names** are chosen when a job first starts, with the paths of all
  other unfinished jobs passed to ``resolve_collision``, so two parallel
  downloads never write the same file.

Threads: one control thread decides what starts when; each running job has a
reader thread for its worker's events. Public methods are safe to call from
any thread (the UI thread, normally). No Qt here: the UI subscribes with
``listener`` and turns calls into signals.
"""

from __future__ import annotations

import contextlib
import logging
import random
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from getthatvid.config import Settings
from getthatvid.core.errors import ErrorCode, ErrorInfo, classify
from getthatvid.core.filenames import (
    _ORIGINAL_AUDIO_EXTS,
    FilenameError,
    OutputName,
    build_name,
    resolve_collision,
)
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.worker import WorkerJob
from getthatvid.services.store import FINISHED, JobRecord, JobState, Store

log = logging.getLogger(__name__)

MAX_AUTO_RETRIES = 3
STOP_TIMEOUT_S = 15  # how long shutdown waits for a killed worker to exit
RECORDING = "recording"  # the worker's phase while a live stream downloads (M4.4)

Q, R, P, D, F, C = (
    JobState.QUEUED, JobState.RUNNING, JobState.PAUSED,
    JobState.DONE, JobState.FAILED, JobState.CANCELLED,
)  # fmt: skip

TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    # queued -> done/failed without running: "skip if exists", or no usable name
    Q: frozenset({R, P, C, D, F}),
    R: frozenset({D, F, P, C, Q}),  # running -> queued: automatic retry
    P: frozenset({Q, C}),  # resume, cancel
    F: frozenset({Q, C}),  # retry, cancel (so "clear finished" and delete treat it alike)
    C: frozenset({Q}),  # retry (F06: cancelled jobs can be restarted)
    D: frozenset(),  # re-downloading makes a new job (M2.3)
}


class InvalidTransition(Exception):
    def __init__(self, job_id: int, current: JobState, action: str) -> None:
        super().__init__(f"Can't {action} job {job_id}: it is {current.value}")
        self.job_id, self.current, self.action = job_id, current, action


# --- workers -----------------------------------------------------------------------


class WorkerHandle(Protocol):
    """What the scheduler needs from a worker (worker_client.WorkerProcess)."""

    def events(self) -> Iterator[dict[str, Any]]: ...
    def kill(self) -> None: ...
    def stop(self) -> None: ...  # end a live recording, keeping it
    def wait(self, timeout: float | None = None) -> int: ...
    @property
    def stderr_tail(self) -> list[str]: ...


def _start_process(job_path: Path) -> WorkerHandle:
    from getthatvid.core.worker_client import WorkerProcess

    return WorkerProcess(job_path)


def backoff_delay(error: ErrorInfo, attempt: int, rng: random.Random) -> float:
    """Seconds before automatic retry number *attempt* (1, 2, 3...): doubling,
    capped, with ±20% jitter so parallel failures don't retry in lockstep."""
    base, cap = (60.0, 900.0) if error.code is ErrorCode.RATE_LIMITED else (5.0, 120.0)
    return min(cap, base * 2 ** (attempt - 1)) * rng.uniform(0.8, 1.2)


# --- partial files -------------------------------------------------------------------

# What yt-dlp and our postprocessors leave next to "<stem>" while a job runs:
# format downloads "<stem>.f137.mp4", ".part"/".ytdl" files, fragments,
# "<stem>.temp.mp4", our "<stem>.__conv__.mp4", thumbnails and subtitles
# waiting to be embedded.
_PARTIAL_RE = re.compile(
    r"""^(?:
        \.f[\w-]+\.\w+(?:\.part(?:-Frag\d+)?)?
      | (?:\.\w+)?\.part(?:-Frag\d+)?(?:\.\w+)?
      | (?:\.\w+)?\.ytdl
      | \.temp\.\w+
      | \.__conv__\.\w+
      | \.(?:webp|jpg|jpeg|png)
      | \.[\w-]+\.(?:vtt|srt|ass|ttml|srv[123]|json3)
    )$""",
    re.VERBOSE | re.IGNORECASE,
)


def partial_files(output: OutputName) -> list[Path]:
    """Leftovers of an unfinished download of *output* (never its final file)."""
    folder, stem = output.stem_path.parent, output.relative[-1]
    if not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        name = path.name
        if path.is_file() and name.startswith(stem) and _PARTIAL_RE.match(name[len(stem) :]):
            found.append(path)
    return sorted(found)


def delete_partial_files(output: OutputName, attempts: int = 10) -> list[Path]:
    """Delete partial files, retrying briefly while Windows still holds a handle
    from the just-killed worker. Returns what couldn't be deleted."""
    left = partial_files(output)
    for _ in range(attempts):
        still = []
        for path in left:
            try:
                path.unlink(missing_ok=True)
            except PermissionError:
                still.append(path)
        if not still:
            return []
        left = still
        time.sleep(0.2)
    log.warning("Couldn't delete partial files: %s", left)
    return left


def total_size(files: Iterable[str]) -> int | None:
    """Combined size of the files that exist, or None if none do."""
    sizes = []
    for f in files:
        with contextlib.suppress(OSError):
            sizes.append(Path(f).stat().st_size)
    return sum(sizes) if sizes else None


def _reserved_paths(output: OutputName) -> set[Path]:
    exts = (output.ext,) if output.ext else _ORIGINAL_AUDIO_EXTS
    return {output.path(e) for e in exts}


# --- the scheduler -------------------------------------------------------------------


class Stop(StrEnum):
    PAUSE = "pause"
    CANCEL = "cancel"
    SHUTDOWN = "shutdown"  # the app is closing: pause, without telling anyone it was asked


@dataclass
class _Run:
    job_id: int
    worker: WorkerHandle
    job_path: Path
    stop: Stop | None = None
    delete_files: bool = False
    files: list[str] | None = None  # from the "done" event
    channel: str | None = None  # from the "done" event
    error: ErrorInfo | None = None  # from the "error" event
    thread: threading.Thread | None = None
    phase: str | None = None  # the newest progress phase


Listener = Callable[[int, str, dict[str, Any]], None]
"""``listener(job_id, kind, data)``: kind is "state" (data: state, error),
"progress" (phase, progress, bytes, total_bytes, speed, eta), "log"
(level, message) or "history" (entry_id: the finished download's history entry)."""


@dataclass
class _Waiting:
    """In-memory start times that aren't worth persisting."""

    not_before: dict[int, float] = field(default_factory=dict)  # job -> retry time
    playlist_next: dict[str, float] = field(default_factory=dict)  # playlist -> earliest start


class Scheduler:
    def __init__(
        self,
        store: Store,
        runtime_dir: Path,
        *,
        settings: Callable[[], Settings] = Settings,
        ytdlp_options: Callable[[], dict[str, Any]] = dict,
        start_worker: Callable[[Path], WorkerHandle] = _start_process,
        listener: Listener | None = None,
        max_auto_retries: int = MAX_AUTO_RETRIES,
        backoff: Callable[[ErrorInfo, int, random.Random], float] = backoff_delay,
        rng: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.runtime_dir = runtime_dir
        self._settings = settings
        self._ytdlp_options = ytdlp_options
        self._start_worker = start_worker
        self._listener = listener
        self.max_auto_retries = max_auto_retries
        self._backoff = backoff
        self._rng = rng or random.Random()
        self._clock = clock

        self._cond = threading.Condition()
        self._runs: dict[int, _Run] = {}
        self._waiting = _Waiting()
        self._held = False  # pause_all() holds new starts until resume_all()
        self._stopping = False
        self._thread: threading.Thread | None = None

    # --- lifecycle ------------------------------------------------------------------

    def start(self) -> list[int]:
        """Reset jobs a crash left running to paused, then start scheduling.
        Returns the reset job ids."""
        reset = self.store.reset_interrupted()
        for jid in reset:
            self._notify(jid, "state", {"state": P, "error": None})
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()
        return reset

    def shutdown(self, timeout: float = STOP_TIMEOUT_S) -> None:
        """Stop scheduling; running downloads are killed and saved as paused so
        they resume next time."""
        with self._cond:
            self._stopping = True
            runs = list(self._runs.values())
            for run in runs:
                run.stop = run.stop or Stop.SHUTDOWN
            self._cond.notify_all()
        for run in runs:
            run.worker.kill()
        for run in runs:
            if run.thread:
                run.thread.join(timeout)
        if self._thread:
            self._thread.join(timeout)

    def __enter__(self) -> Scheduler:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()

    def settings_changed(self) -> None:
        """Settings were edited: look again (e.g. more downloads at once may start now)."""
        self._wake()

    @property
    def held(self) -> bool:
        """True after ``pause_all()`` until ``resume_all()``: nothing new starts."""
        with self._cond:
            return self._held

    @property
    def running(self) -> list[int]:
        with self._cond:
            return list(self._runs)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until nothing runs and nothing queued can start (for tests and
        "quit when done"). Returns False on timeout."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while self._runs or (not self._held and self._startable_exists()):
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return False
                self._cond.wait(0.05 if left is None else min(left, 0.05))
        return True

    # --- queue editing ----------------------------------------------------------------

    def add(self, specs: Iterable[JobSpec]) -> list[int]:
        ids = self.store.add_jobs(list(specs))
        for jid in ids:
            self._notify(jid, "state", {"state": Q, "error": None})
        self._wake()
        return ids

    def move(self, job_id: int, *, before: int | None = None) -> None:
        self.store.move(job_id, before=before)
        self._wake()

    def reorder(self, job_ids: Sequence[int]) -> None:
        self.store.reorder(job_ids)
        self._wake()

    def remove(self, job_ids: Iterable[int], *, delete_files: bool = False) -> None:
        """Remove jobs from the queue; running ones are cancelled first."""
        ids = list(job_ids)
        for jid in ids:
            job = self._job(jid)
            if job.state not in FINISHED:
                self.cancel(jid, delete_files=delete_files)
        for jid in ids:
            self._wait_stopped(jid)
        self.store.delete_jobs(ids)
        self._wake()

    def clear_finished(self) -> int:
        """Remove done, failed and cancelled jobs (F06: failures and cancels too)."""
        n = self.store.clear_finished()
        self._wake()
        return n

    # --- per-job actions --------------------------------------------------------------

    def stop_recording(self, job_id: int) -> bool:
        """End a live recording and keep it: the job then finishes as done.
        False when the job isn't recording (nothing happens)."""
        with self._cond:
            run = self._runs.get(job_id)
            if run is None or run.phase != RECORDING or run.stop is not None:
                return False
            run.worker.stop()
            return True

    def pause(self, job_id: int) -> None:
        with self._cond:
            run = self._runs.get(job_id)
            if run is not None and run.phase == RECORDING and run.stop is None:
                # A live stream can't be resumed where it stopped (resuming would
                # start a new recording over the old one), so pausing keeps what
                # was recorded and finishes the job.
                run.worker.stop()
                return
            if run is not None:
                if run.stop is None:
                    run.stop = Stop.PAUSE
                    run.worker.kill()
                return  # finishing the run writes PAUSED (or DONE if it just finished)
            job = self._check(job_id, P, "pause")
            self._waiting.not_before.pop(job_id, None)
            self._set_state(job.id, P)

    def resume(self, job_id: int) -> None:
        with self._cond:
            self._check(job_id, Q, "resume", allowed_from={P})
            self._set_state(job_id, Q)
            self._cond.notify_all()

    def retry(self, job_id: int) -> None:
        """Run a failed or cancelled job again (attempt counter reset)."""
        with self._cond:
            job = self._check(job_id, Q, "retry", allowed_from={F, C})
            fields: dict[str, Any] = {"attempts": 0, "phase": None, "progress": None}
            if job.state is C:  # its partial files may be gone: pick the name afresh
                fields["output"] = None
            self.store.update_job(job_id, **fields)
            self._set_state(job_id, Q)
            self._cond.notify_all()

    def cancel(self, job_id: int, *, delete_files: bool = False) -> None:
        with self._cond:
            run = self._runs.get(job_id)
            if run is not None:
                run.delete_files = run.delete_files or delete_files
                if run.stop in (None, Stop.PAUSE):
                    first = run.stop is None
                    run.stop = Stop.CANCEL
                    if first:
                        run.worker.kill()
                return
            job = self._check(job_id, C, "cancel")
            self._waiting.not_before.pop(job_id, None)
            self._set_state(job_id, C)
        if delete_files and job.output is not None:
            delete_partial_files(job.output)

    def pause_all(self) -> None:
        """Pause every running and queued job, and hold new starts."""
        with self._cond:
            self._held = True
            ids = [j.id for j in self.store.jobs([R, Q])]
        for jid in ids:
            with contextlib.suppress(InvalidTransition, KeyError):
                self.pause(jid)

    def resume_all(self) -> None:
        with self._cond:
            self._held = False
            for job in self.store.jobs([P]):
                self._set_state(job.id, Q)
            self._cond.notify_all()

    # --- internals: state -------------------------------------------------------------

    def _job(self, job_id: int) -> JobRecord:
        job = self.store.get_job(job_id)
        if job is None:
            raise KeyError(job_id)
        return job

    def _check(
        self,
        job_id: int,
        target: JobState,
        action: str,
        allowed_from: set[JobState] | None = None,
    ) -> JobRecord:
        job = self._job(job_id)
        ok = target in TRANSITIONS[job.state]
        if allowed_from is not None:
            ok = ok and job.state in allowed_from
        if not ok:
            raise InvalidTransition(job_id, job.state, action)
        return job

    def _set_state(
        self,
        job_id: int,
        state: JobState,
        *,
        error: ErrorInfo | None = None,
        files: Sequence[str] | None = None,
    ) -> None:
        self.store.set_state(job_id, state, error=error, files=files)
        self._notify(job_id, "state", {"state": state, "error": error})

    def _notify(self, job_id: int, kind: str, data: dict[str, Any]) -> None:
        if self._listener is None:
            return
        try:
            self._listener(job_id, kind, data)
        except Exception:  # a broken listener must not stop downloads
            log.exception("Scheduler listener failed")

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _wait_stopped(self, job_id: int, timeout: float = STOP_TIMEOUT_S) -> None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while job_id in self._runs and time.monotonic() < deadline:
                self._cond.wait(0.05)

    # --- internals: deciding what starts ----------------------------------------------

    def _slots(self) -> int:
        return max(1, int(self._settings().parallel_downloads))

    def _ready_at(self, job: JobRecord, now: float) -> float:
        """The earliest time *job* may start (<= now: it may start now)."""
        when = self._waiting.not_before.get(job.id, 0.0)
        pid = job.spec.playlist_id
        if pid is not None:
            when = max(when, self._waiting.playlist_next.get(pid, 0.0))
        return when

    def _startable_exists(self) -> bool:
        return bool(self.store.next_queued(1))

    def _loop(self) -> None:
        with self._cond:
            while not self._stopping:
                timeout = None
                try:
                    timeout = self._start_due()
                except Exception:
                    log.exception("Scheduler loop failed; trying again shortly")
                    timeout = 1.0
                self._cond.wait(timeout if timeout is not None else 1.0)

    def _start_due(self) -> float | None:
        """Start every job that may start now. Returns seconds until the next
        waiting job could start, or None."""
        if self._held:
            return None
        free = self._slots() - len(self._runs)
        if free <= 0:
            return None
        now = self._clock()
        next_wake = None
        for job in self.store.jobs([Q]):
            if free <= 0:
                break
            if job.id in self._runs:
                continue
            ready = self._ready_at(job, now)
            if ready > now:
                next_wake = ready - now if next_wake is None else min(next_wake, ready - now)
                continue
            if self._launch(job, now):
                free -= 1
        return next_wake

    def _output_for(self, job: JobRecord) -> tuple[OutputName, OutputName | None]:
        """``(wanted, resolved)`` output names. A name kept from an earlier run is
        reused so its .part files resume; otherwise the name is built and checked
        against every other unfinished job. ``resolved`` None means "skip: the
        file exists"."""
        if job.output is not None:
            return job.output, job.output
        settings = self._settings()
        name = build_name(
            job.spec,
            settings.download_dir(),
            template=job.spec.filename or settings.filename_template,
        )
        taken: set[Path] = set()
        for other in self.store.jobs([Q, R, P, F]):
            if other.id != job.id and other.output is not None:
                taken |= _reserved_paths(other.output)
        return name, resolve_collision(name, settings.collision_policy, taken)

    def _launch(self, job: JobRecord, now: float) -> bool:
        """Start *job* (called with the lock held). Returns True if it now runs."""
        try:
            wanted, output = self._output_for(job)
        except (FilenameError, OSError) as exc:
            self._set_state(job.id, F, error=classify(exc))
            return False
        if output is None:  # collision policy "skip"
            existing = [str(p) for p in sorted(_reserved_paths(wanted)) if p.exists()]
            self.store.update_job(job.id, phase="skipped")
            self._set_state(job.id, D, files=existing)
            return False

        settings = self._settings()
        wjob = WorkerJob(job.spec, output, settings.collision_policy, self._ytdlp_options())
        job_path = self.runtime_dir / f"job-{job.id}.json"
        try:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            wjob.write(job_path)
            self.store.update_job(job.id, output=output)
            worker = self._start_worker(job_path)
        except Exception as exc:
            log.exception("Couldn't start a worker for job %s", job.id)
            self._set_state(job.id, F, error=classify(exc))
            return False

        self._waiting.not_before.pop(job.id, None)
        pid = job.spec.playlist_id
        if pid is not None and settings.playlist_delay_enabled:
            lo, hi = settings.playlist_delay_min_s, settings.playlist_delay_max_s
            self._waiting.playlist_next[pid] = now + self._rng.uniform(lo, hi)

        run = _Run(job.id, worker, job_path)
        self._runs[job.id] = run
        self._set_state(job.id, R)
        run.thread = threading.Thread(
            target=self._follow, args=(run,), name=f"job-{job.id}", daemon=True
        )
        run.thread.start()
        return True

    # --- internals: following a worker ------------------------------------------------

    def _follow(self, run: _Run) -> None:
        jid = run.job_id
        try:
            for event in run.worker.events():
                kind = event.get("event")
                if kind == "progress":
                    run.phase = event.get("phase")
                    fields = {
                        "phase": event.get("phase"),
                        "progress": event.get("pct"),
                        "bytes": event.get("bytes"),
                        "total_bytes": event.get("total"),
                        "speed": event.get("speed"),
                        "eta": event.get("eta"),
                    }
                    self.store.report_progress(jid, **fields)
                    self._notify(jid, "progress", fields)
                elif kind == "log":
                    self._notify(jid, "log", {"level": event.get("level"),
                                              "message": event.get("message")})  # fmt: skip
                elif kind == "done":
                    run.files = [str(f) for f in event.get("files") or []]
                    run.channel = event.get("channel")
                elif kind == "error":
                    run.error = ErrorInfo.from_dict(event.get("error") or {})
        except Exception:
            log.exception("Reading events from job %s failed", jid)
        try:
            code = run.worker.wait(STOP_TIMEOUT_S)
        except Exception:
            log.exception("Job %s's worker didn't exit; killing it", jid)
            run.worker.kill()
            code = -1
        try:
            self._finish(run, code)
        except Exception:
            log.exception("Finishing job %s failed", jid)
        finally:
            with self._cond:
                self._runs.pop(jid, None)
                self._cond.notify_all()
            with contextlib.suppress(OSError):
                run.job_path.unlink(missing_ok=True)

    def _finish(self, run: _Run, code: int) -> None:
        """Write the outcome of a finished worker."""
        jid = run.job_id
        with self._cond:
            stop, delete = run.stop, run.delete_files
        if run.files is not None:  # finished before (or despite) a pause/cancel
            self.store.flush()
            entry = self.store.complete_job(
                jid, run.files, channel=run.channel, size=total_size(run.files)
            )
            self._notify(jid, "state", {"state": D, "error": None})
            self._notify(jid, "history", {"entry_id": entry})
            return
        if stop in (Stop.PAUSE, Stop.SHUTDOWN):
            self.store.flush()
            self._set_state(jid, P)
            return
        if stop is Stop.CANCEL:
            self.store.flush()
            self._set_state(jid, C)
            if delete:
                job = self.store.get_job(jid)
                if job is not None and job.output is not None:
                    delete_partial_files(job.output)
            return

        error = run.error or classify(
            f"The download stopped unexpectedly (exit code {code}).",
            detail="\n".join(run.worker.stderr_tail),
        )
        job = self._job(jid)
        attempt = job.attempts + 1
        self.store.flush()
        if error.retryable and attempt <= self.max_auto_retries:
            delay = self._backoff(error, attempt, self._rng)
            with self._cond:
                self._waiting.not_before[jid] = self._clock() + delay
            self.store.update_job(jid, state=Q, error=error, attempts=attempt, phase="retrying",
                                  speed=None, eta=None)  # fmt: skip
            self._notify(jid, "state", {"state": Q, "error": error, "retry_in": delay})
            return
        self._set_state(jid, F, error=error)
