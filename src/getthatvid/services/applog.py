"""App logging, per-job logs and the diagnostics report (sweep_01.md M3.9, F18).

* ``setup_logging()`` sends the "getthatvid" logger to ``logs/app.log``
  (rotating: 5 files of 2 MB) and to a ``MemoryLog``, the last few thousand
  lines kept in memory for the log viewer and "Copy diagnostics".
* ``JobLogs`` keeps a short log per job from the scheduler's events: state
  changes, yt-dlp warnings and errors, and the full error detail when a job
  fails. Each line also goes to the app log with structured fields
  (``[job=12 video=dQw4w9WgXcQ state=failed code=NETWORK]``, M5.1), so one
  job's story can be pulled out of app.log with a search.
* ``diagnostics_report()`` builds the text "Copy diagnostics" puts on the
  clipboard: versions and programs, settings with private data scrubbed, and
  the last 200 log lines.

No Qt here.
"""

from __future__ import annotations

import getpass
import logging
import os
import re
import threading
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

ROOT_LOGGER = "getthatvid"
LOG_FILE = "app.log"
FILE_BYTES = 2 * 1024 * 1024
FILE_BACKUPS = 4  # app.log plus 4 old ones: 5 files of 2 MB
MEMORY_LINES = 5000
JOB_LINES = 500
DIAGNOSTIC_LINES = 200
FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

log = logging.getLogger(__name__)
job_log = logging.getLogger(f"{ROOT_LOGGER}.jobs")


# --- structured fields ----------------------------------------------------------------


def format_fields(fields: Mapping[str, Any]) -> str:
    """``job=12 video=abc title="Two words"``: None values are left out, values
    with spaces, quotes or ``=`` are quoted."""
    parts = []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        text = str(value)
        if any(c in text for c in ' "=[]') or "\n" in text:
            text = '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'
        parts.append(f"{key}={text}")
    return " ".join(parts)


class FieldsFormatter(logging.Formatter):
    """Adds a record's ``fields`` (from ``extra={"fields": {...}}``) after the
    message, before any traceback: ``message  [job=12 video=abc]``."""

    def formatMessage(self, record: logging.LogRecord) -> str:
        text = super().formatMessage(record)
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            shown = format_fields(fields)
            if shown:
                text = f"{text}  [{shown}]"
        return text


def _formatter() -> logging.Formatter:
    return FieldsFormatter(FORMAT, DATE_FORMAT)


class MemoryLog(logging.Handler):
    """Keeps the last *capacity* formatted lines. Thread-safe."""

    def __init__(self, capacity: int = MEMORY_LINES) -> None:
        super().__init__()
        self._lines: deque[tuple[int, str]] = deque(maxlen=capacity)
        self._guard = threading.Lock()
        self.count = 0  # lines ever added: the viewer refreshes when it changes
        self.setFormatter(_formatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record)
        except Exception:
            self.handleError(record)
            return
        with self._guard:
            for line in text.splitlines() or [""]:
                self._lines.append((record.levelno, line))
            self.count += 1

    def lines(self, last: int | None = None, min_level: int = logging.NOTSET) -> list[str]:
        with self._guard:
            items = [text for level, text in self._lines if level >= min_level]
        return items[-last:] if last else items


def setup_logging(
    logs_dir: Path | None, level: str = "INFO", memory: MemoryLog | None = None
) -> MemoryLog:
    """Log the app to *logs_dir*/app.log and to memory. Safe to call again
    (handlers from an earlier call are replaced). Returns the memory log."""
    root = logging.getLogger(ROOT_LOGGER)
    for handler in list(root.handlers):
        if getattr(handler, "_getthatvid", False):
            root.removeHandler(handler)
            handler.close()
    memory = memory or MemoryLog()
    memory._getthatvid = True  # type: ignore[attr-defined]
    root.addHandler(memory)
    if logs_dir is not None:
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            file = RotatingFileHandler(
                logs_dir / LOG_FILE, maxBytes=FILE_BYTES, backupCount=FILE_BACKUPS,
                encoding="utf-8", delay=True,
            )  # fmt: skip
        except OSError as exc:
            log.warning("Can't write the log file in %s: %s", logs_dir, exc)
        else:
            file.setFormatter(_formatter())
            file._getthatvid = True  # type: ignore[attr-defined]
            root.addHandler(file)
    root.propagate = False
    set_level(level)
    return memory


def set_level(level: str) -> None:
    logging.getLogger(ROOT_LOGGER).setLevel(getattr(logging, str(level).upper(), logging.INFO))


def startup_fields(qt_version: str | None = None) -> dict[str, Any]:
    """What the first line of each session says: versions and how it runs."""
    import platform
    import sys

    from getthatvid import __version__
    from getthatvid.core import ytdlp_runtime

    return {
        "version": __version__,
        "python": platform.python_version(),
        "qt": qt_version,
        "ytdlp": ytdlp_runtime.active().version,
        "os": platform.platform(terse=True),
        "build": "frozen" if getattr(sys, "frozen", False) else "source",
        "pid": os.getpid(),
    }


# --- per-job logs ---------------------------------------------------------------------


@dataclass(frozen=True)
class JobLine:
    when: datetime
    level: str  # "info", "warning", "error"
    message: str

    def text(self) -> str:
        return f"{self.when:%H:%M:%S} {self.level.upper():<7} {self.message}"


STATE_TEXT = {
    "queued": "Waiting to start",
    "running": "Started",
    "paused": "Paused",
    "done": "Finished",
    "failed": "Failed",
    "cancelled": "Cancelled",
}
_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING,
           "error": logging.ERROR}  # fmt: skip


Describe = Callable[[int], Mapping[str, Any]]
"""``describe(job_id)``: fields that don't change for a job, such as
``{"video": "dQw4w9WgXcQ", "playlist": "PL..."}``. Asked once per job."""


class JobLogs:
    """A short log per job, fed with the scheduler's ``(job_id, kind, data)``
    events. Thread-safe, so it can listen on the scheduler's threads.

    Every line also goes to the app log as ``job N: message`` with structured
    fields: the job, what *describe* says about it, and the event's own
    (state, error code, retry delay). Phase changes ("download", "merge",
    "convert"...) go to the app log only, at debug level."""

    def __init__(self, capacity: int = JOB_LINES, describe: Describe | None = None) -> None:
        self.capacity = capacity
        self._describe = describe
        self._about: dict[int, dict[str, Any]] = {}
        self._logs: dict[int, deque[JobLine]] = {}
        self._last_state: dict[int, str] = {}
        self._last_phase: dict[int, str] = {}
        self._guard = threading.Lock()
        self.count = 0

    def add(self, job_id: int, level: str, message: str, **fields: Any) -> None:
        level = level if level in _LEVELS else "info"
        with self._guard:
            lines = self._logs.setdefault(job_id, deque(maxlen=self.capacity))
            lines.append(JobLine(datetime.now(), level, message))
            self.count += 1
        self._to_app_log(job_id, _LEVELS[level], message, fields)

    def fields(self, job_id: int) -> dict[str, Any]:
        """``{"job": id, ...describe(id)}``, cached per job."""
        with self._guard:
            about = self._about.get(job_id)
        if about is None:
            about = {}
            if self._describe is not None:
                try:
                    about = dict(self._describe(job_id) or {})
                except Exception as exc:  # a log line must never break the app
                    log.debug("Can't describe job %d: %s", job_id, exc)
                    about = {}
            if about:
                with self._guard:
                    self._about[job_id] = about
        return {"job": job_id, **about}

    def _to_app_log(self, job_id: int, level: int, message: str, fields: dict[str, Any]) -> None:
        if job_log.isEnabledFor(level):
            extra = {"fields": {**self.fields(job_id), **fields}}
            job_log.log(level, "job %d: %s", job_id, message, extra=extra)

    def on_event(self, job_id: int, kind: str, data: dict[str, Any]) -> None:
        if kind == "log":
            message = str(data.get("message") or "").strip()
            if message:
                self.add(job_id, str(data.get("level") or "info"), message, event="ytdlp")
        elif kind == "state":
            self._state(job_id, data)
        elif kind == "progress":
            self._phase(job_id, data)
        elif kind == "history":
            self._to_app_log(job_id, logging.DEBUG, "Saved to history",
                             {"history": data.get("entry_id")})  # fmt: skip

    def _phase(self, job_id: int, data: dict[str, Any]) -> None:
        phase = str(data.get("phase") or "")
        if not phase:
            return
        with self._guard:
            same = self._last_phase.get(job_id) == phase
            self._last_phase[job_id] = phase
        if not same:
            self._to_app_log(job_id, logging.DEBUG, f"Phase: {phase}", {"phase": phase})

    def _state(self, job_id: int, data: dict[str, Any]) -> None:
        state = str(data.get("state") or "")  # JobState is a StrEnum
        error = data.get("error")
        retry_in = data.get("retry_in")
        with self._guard:
            same = self._last_state.get(job_id) == state and error is None
            self._last_state[job_id] = state
            self._last_phase.pop(job_id, None)
        if same:
            return
        if error is not None:
            title, detail = _error_parts(error)
            fields = {"state": state, "code": _error_code(error)}
            if retry_in is not None:
                fields["retry_in"] = f"{retry_in:.0f}s"
                self.add(job_id, "warning", f"{title}. Trying again in {retry_in:.0f} s", **fields)
            else:
                self.add(job_id, "error", f"{STATE_TEXT.get(state, state)}: {title}", **fields)
            if detail:
                self.add(job_id, "error" if retry_in is None else "warning", detail, **fields)
            return
        self.add(job_id, "info", STATE_TEXT.get(state, state), state=state)

    def lines(self, job_id: int, min_level: int = logging.NOTSET) -> list[str]:
        with self._guard:
            items = list(self._logs.get(job_id, ()))
        return [line.text() for line in items if _LEVELS[line.level] >= min_level]

    def has(self, job_id: int) -> bool:
        with self._guard:
            return bool(self._logs.get(job_id))

    def forget(self, job_ids: Iterable[int]) -> None:
        with self._guard:
            for jid in job_ids:
                self._logs.pop(jid, None)
                self._last_state.pop(jid, None)
                self._last_phase.pop(jid, None)
                self._about.pop(jid, None)


def _error_parts(error: Any) -> tuple[str, str]:
    """(title, detail) from an ErrorInfo or its dict form."""
    get = error.get if isinstance(error, dict) else lambda k, d="": getattr(error, k, d)
    title = str(get("title", "") or "Something went wrong")
    detail = str(get("detail", "") or get("message", "") or "").strip()
    return title, detail


def _error_code(error: Any) -> str | None:
    code = error.get("code") if isinstance(error, dict) else getattr(error, "code", None)
    return str(getattr(code, "value", code)) if code else None


# --- scrubbing and the diagnostics report ---------------------------------------------

_HIDDEN = "<hidden>"
# Settings that are fine to show as they are: choices, numbers, the name template.
PUBLIC_SETTINGS = frozenset(
    {
        "filename_template", "collision_policy", "parallel_downloads",
        "playlist_delay_enabled", "playlist_delay_min_s", "playlist_delay_max_s",
        "theme", "clipboard_watch", "close_to_tray", "notifications", "cookies_source",
        "crash_reports", "ytdlp_auto_update", "app_update_mode", "update_channel",
        "log_level", "schema_version",
    }
)  # fmt: skip
PATH_SETTINGS = frozenset({"download_folder", "binaries_dir"})


class Scrubber:
    """Removes the user's name and home folder from text."""

    def __init__(self, home: str | None = None, user: str | None = None) -> None:
        self.home = home if home is not None else str(Path.home())
        if user is None:
            try:
                user = getpass.getuser()
            except Exception:
                user = os.environ.get("USERNAME", "")
        self.user = user or ""
        patterns = []
        if self.home and len(self.home) > 3:
            for form in {self.home, self.home.replace("\\", "/")}:
                patterns.append(re.escape(form))
        self._home_re = re.compile("|".join(patterns), re.IGNORECASE) if patterns else None
        self._user_re = (
            re.compile(rf"(?<![\w]){re.escape(self.user)}(?![\w])", re.IGNORECASE)
            if len(self.user) >= 2
            else None
        )

    def __call__(self, text: str) -> str:
        if self._home_re is not None:
            text = self._home_re.sub("%USERPROFILE%", text)
        if self._user_re is not None:
            text = self._user_re.sub("<user>", text)
        return text


def scrub_settings(data: dict[str, Any], scrub: Scrubber) -> list[tuple[str, str]]:
    """Settings as (name, value) rows with private data hidden: folders keep
    only their shape (home folder and user name removed), the cookies file and
    any setting this version doesn't know are hidden."""
    rows = []
    for key in sorted(data):
        value = data[key]
        if key in PUBLIC_SETTINGS:
            shown = str(value)
        elif key in PATH_SETTINGS:
            shown = scrub(str(value)) if value else "(default)"
        elif key == "cookies_file":
            shown = "(set)" if value else "(not set)"
        else:
            shown = _HIDDEN
        rows.append((key, shown))
    return rows


def diagnostics_report(
    rows: Sequence[tuple[str, str]],
    problems: Sequence[str],
    settings: dict[str, Any],
    log_lines: Sequence[str],
    scrub: Scrubber | None = None,
) -> str:
    """The text "Copy diagnostics" puts on the clipboard."""
    scrub = scrub or Scrubber()

    def table(items: Sequence[tuple[str, str]]) -> list[str]:
        width = max((len(k) for k, _ in items), default=0)
        return [f"{k:<{width}}  {scrub(str(v))}" for k, v in items]

    out = ["== Versions and programs =="]
    out += table(rows)
    if problems:
        out += ["", "Problems:"] + [f"  - {scrub(p)}" for p in problems]
    out += ["", "== Settings (private data hidden) =="]
    out += table(scrub_settings(settings, scrub))
    tail = list(log_lines)[-DIAGNOSTIC_LINES:]
    out += ["", f"== Last {len(tail)} log lines =="]
    out += [scrub(line) for line in tail] or ["(the log is empty)"]
    return "\n".join(out) + "\n"


__all__ = [
    "DIAGNOSTIC_LINES",
    "FieldsFormatter",
    "JobLogs",
    "MemoryLog",
    "Scrubber",
    "diagnostics_report",
    "format_fields",
    "scrub_settings",
    "set_level",
    "setup_logging",
    "startup_fields",
]
