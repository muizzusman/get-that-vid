r"""Opt-in crash reports through Sentry (sweep_01.md M5.2, D22, D25).

Nothing is loaded or sent unless the user ticked "Send crash reports" *and*
this build has a DSN (the address reports go to). The DSN is written into
``getthatvid/_build_info.py`` by ``scripts/write_build_info.py`` when the app is
built; without that file, as in a source checkout, reporting is off. Set
``GETTHATVID_SENTRY_DSN`` to try it from source.

What a report holds is an allowlist, built here from scratch:

* each error's type, its message after ``scrub_message``, and where it
  happened (file inside the app or library, function, line number);
* the app, Windows, Python, Qt and yt-dlp versions, and the error's origin.

Only the *text* of a traceback is read, so variables and source lines never
get in. The SDK's own integrations are off, and ``before_send`` drops anything
it adds by itself, such as the computer's name.

No Qt here.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import sys
import threading
import traceback
from collections.abc import Callable, Iterable
from typing import Any

from getthatvid import __version__
from getthatvid.core import ytdlp_runtime
from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.services.applog import Scrubber

DSN_ENV = "GETTHATVID_SENTRY_DSN"
MAX_REPORTS = 10  # per session, so a repeating error can't use up the free tier
MAX_MESSAGE = 500
MAX_FRAMES = 60
MAX_ERRORS = 5  # chained exceptions in one report
CLOSE_TIMEOUT_S = 2.0

log = logging.getLogger(__name__)


def build_dsn() -> str:
    """Where this build sends reports; "" means reporting is off."""
    override = os.environ.get(DSN_ENV, "").strip()
    if override:
        return override
    try:
        from getthatvid import _build_info  # type: ignore[attr-defined]
    except ImportError:
        return ""
    return str(getattr(_build_info, "SENTRY_DSN", "") or "").strip()


# --- scrubbing ------------------------------------------------------------------------

_MEDIA = (
    r"mp4|mkv|webm|m4a|mp3|opus|ogg|flac|wav|mov|srt|vtt|ass|jpg|jpeg|png|webp|part|ytdl|json|txt"
)
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), replacement)
    for pattern, replacement in (
        (r"\b[a-z][a-z0-9+.-]*://\S+", "<url>"),
        (r"\b(?:[\w-]+\.)*(?:youtube\.com|youtu\.be|googlevideo\.com|ytimg\.com)\S*", "<url>"),
        # Paths can hold spaces, quotes and titles, so everything after one goes too.
        (r"\b[a-z]:[\\/].*", "<path>"),
        (r"\\\\[^\\\s].*", "<path>"),
        (r"(['\"])(?:(?!\1).)*[\\/](?:(?!\1).)*\1", "<path>"),
        (rf"[^:'\"\n]*\.(?:{_MEDIA})\b", " <file>"),
        (r"[\w.+-]+@[\w-]+\.[\w.-]+", "<email>"),
        (r"(?<![\w.])@[\w.-]+", "<channel>"),
        (r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "<ip>"),
        # Playlist and channel IDs, cookies, tokens.
        (r"(?<![\w-])[\w-]{24,}(?![\w-])", "<id>"),
        (r"(?<![\w-])(?:PL|UU|UC|OL|RD|FL)[\w-]{10,}(?![\w-])", "<id>"),
    )
)
_ID_RE = re.compile(r"(?<![\w-])[\w-]{11}(?![\w-])")
_YTDLP_ID_RE = re.compile(r"(\[[\w:]+\]\s+)[\w-]+(?=:)")  # "[youtube] <id>: message"


def _hide_video_id(match: re.Match[str]) -> str:
    """Video IDs are 11 characters, and so are words like "unavailable": only
    plain words (all lower, all upper, or Capitalised letters) are kept."""
    text = match.group()
    word = text.isascii() and text.isalpha() and (text[1:].islower() or text.isupper())
    return text if word else "<video>"


def scrub_message(
    text: str, private: Iterable[str | None] = (), scrub: Scrubber | None = None
) -> str:
    """An error message without links, IDs, paths, file names, the user's name
    or any of the *private* texts (a job's title, for example)."""
    for secret in sorted({p for p in private if p and len(p) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(secret), "<private>", text, flags=re.IGNORECASE)
    text = _YTDLP_ID_RE.sub(r"\1<video>", text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    text = _ID_RE.sub(_hide_video_id, text)
    text = (scrub or Scrubber())(text).strip()
    return text if len(text) <= MAX_MESSAGE else text[: MAX_MESSAGE - 1] + "…"


def code_path(filename: str) -> str:
    """A source file's path from its package on: nothing about where it's installed."""
    path = filename.replace("\\", "/")
    if path.startswith("<"):  # "<frozen importlib._bootstrap>"
        return path
    parts = path.split("/")
    for marker in ("site-packages", "getthatvid"):
        if marker in parts[:-1]:
            at = len(parts) - 1 - parts[::-1].index(marker)
            return "/".join(parts[at + 1 :] if marker == "site-packages" else parts[at:])
    for package in ytdlp_runtime.PACKAGES:  # an updated copy (M7.1)
        if package in parts[:-1]:
            return "/".join(parts[parts.index(package) :])
    return parts[-1] if parts[-1].endswith((".py", ".pyd", ".dll")) else "<file>"


# --- from a traceback's text to a report ----------------------------------------------

_FRAME_RE = re.compile(r'^\s+File "(?P<file>.+)", line (?P<line>\d+)(?:,)? in (?P<func>.+)$')
_ERROR_RE = re.compile(r"^(?P<type>[A-Za-z_]\w*(?:\.\w+)*)(?:: (?P<value>.*))?$")
_FATAL_RE = re.compile(r"^(?:Windows fatal exception|Fatal Python error): (?P<what>.+)$")


def _frame(match: re.Match[str]) -> dict[str, Any]:
    path = code_path(match["file"])
    return {
        "filename": path,
        "function": match["func"].strip(),
        "lineno": int(match["line"]),
        "in_app": path.startswith("getthatvid/"),
    }


def parse_traceback(text: str) -> list[dict[str, Any]]:
    """The errors in a Python traceback, or in a ``faulthandler`` dump, oldest
    first: ``{"type", "value", "frames"}``. Source lines are left out."""
    lines = text.splitlines()
    fatal = [i for i, line in enumerate(lines) if _FATAL_RE.match(line)]
    if fatal:
        return [_parse_fatal(lines[fatal[-1] :])]
    errors: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    for line in lines:
        if frame := _FRAME_RE.match(line):
            frames.append(_frame(frame))
        elif frames and (error := _ERROR_RE.match(line)):
            errors.append({"type": error["type"], "value": error["value"] or "",
                           "frames": frames[-MAX_FRAMES:]})  # fmt: skip
            frames = []
    return errors[-MAX_ERRORS:]


def _parse_fatal(lines: list[str]) -> dict[str, Any]:
    head = _FATAL_RE.match(lines[0])
    assert head is not None
    frames: list[dict[str, Any]] = []
    current = False
    for line in lines[1:]:
        if frame := _FRAME_RE.match(line):
            if current:
                frames.append(_frame(frame))
        elif line.strip():
            current = line.startswith("Current thread")
    # faulthandler lists the newest call first; reports want it last
    return {"type": "HardCrash", "value": head["what"], "frames": frames[:MAX_FRAMES][::-1]}


def is_harmless_fault(text: str) -> bool:
    """Windows reports some COM errors that Qt handles itself (codes 0x8…) to
    ``faulthandler`` too: the app carries on, so they aren't crashes."""
    found = [m for line in text.splitlines() if (m := _FATAL_RE.match(line))]
    return bool(found) and found[-1]["what"].lower().startswith("code 0x8")


# --- sending --------------------------------------------------------------------------

_EVENT_KEYS = frozenset(
    {"event_id", "timestamp", "level", "platform", "release", "environment", "exception",
     "tags", "contexts", "fingerprint"}
)  # fmt: skip


def _before_send(event: dict[str, Any], _hint: dict[str, Any]) -> dict[str, Any]:
    """The last gate: only what ``CrashReporter`` put in, none of the SDK's additions."""
    clean = {key: value for key, value in event.items() if key in _EVENT_KEYS}
    sdk = event.get("sdk") or {}
    clean["sdk"] = {
        "name": sdk.get("name", "sentry.python"),
        "version": sdk.get("version", ""),
        "settings": {"infer_ip": "never"},  # don't store the sender's IP address
    }
    return clean


def _make_client(dsn: str, **options: Any) -> Any:
    from sentry_sdk import Client  # only ever imported after consent

    return Client(
        dsn=dsn,
        release=f"getthatvid@{__version__}",
        environment="production" if getattr(sys, "frozen", False) else "development",
        server_name="",
        before_send=_before_send,
        default_integrations=False,
        auto_enabling_integrations=False,
        auto_session_tracking=False,
        send_client_reports=False,
        attach_stacktrace=False,
        max_breadcrumbs=0,
        # Set, so SENTRY_* variables on the user's PC can't change them.
        debug=False,
        spotlight=False,
        **options,
    )


def _versions(qt_version: str | None) -> dict[str, str]:
    return {"qt": qt_version or "?", "ytdlp": ytdlp_runtime.active().version}


class CrashReporter:
    """Sends scrubbed error reports while the user allows it. Thread-safe, and
    it never raises: a failing report must not become a second crash."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        qt_version: str | None = None,
        make_client: Callable[[str], Any] = _make_client,
    ) -> None:
        self.dsn = build_dsn() if dsn is None else dsn
        self._qt_version = qt_version
        self._make_client = make_client
        self._client: Any = None
        self._seen: set[tuple[Any, ...]] = set()
        self._guard = threading.RLock()

    @property
    def active(self) -> bool:
        return self._client is not None

    def set_enabled(self, allowed: bool | None) -> None:
        """Follow the user's answer. Withdrawing it drops reports not sent yet."""
        with self._guard:
            if not allowed:
                self._close(0.0)
            elif self._client is None and self.dsn:
                try:
                    self._client = self._make_client(self.dsn)
                except Exception as exc:  # a bad DSN, or the SDK is missing
                    log.warning("Crash reports can't be set up: %s", type(exc).__name__)
                else:
                    log.info("Crash reports are on")

    def close(self) -> None:
        """Give reports on their way a moment to be sent, then stop."""
        with self._guard:
            self._close(CLOSE_TIMEOUT_S)

    def _close(self, timeout: float) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close(timeout=timeout)
            except Exception as exc:
                log.debug("Closing crash reports failed: %s", exc)

    def report_exception(self, exc: BaseException, origin: str = "app") -> bool:
        if self._client is None:
            return False
        try:
            text = "".join(traceback.format_exception(exc))
        except Exception:
            text = ""
        return self.report_text(text, origin, fallback=(type(exc).__name__, str(exc)))

    def report_error(
        self, error: ErrorInfo | None, origin: str, private: Iterable[str | None] = ()
    ) -> bool:
        """Report an error the app has no explanation for. Known ones (private
        video, no connection…) aren't bugs, so they're never sent."""
        if self._client is None or error is None or error.code is not ErrorCode.UNKNOWN:
            return False
        return self.report_text(error.detail, origin, private, ("UnknownError", error.message))

    def report_previous_crash(self, text: str | None) -> bool:
        """Report what a hard crash left in crash.log last time."""
        if not text or is_harmless_fault(text):
            return False
        return self.report_text(text, "previous-session", fallback=("HardCrash", ""))

    def report_text(
        self,
        text: str,
        origin: str,
        private: Iterable[str | None] = (),
        fallback: tuple[str, str] = ("UnknownError", ""),
    ) -> bool:
        """Report the traceback in *text*, or *fallback* (type, message) if it
        holds none. Returns whether it was handed over for sending."""
        with self._guard:
            if self._client is None:
                return False
            try:
                private = tuple(private)
                errors = parse_traceback(text) or [
                    {"type": fallback[0], "value": fallback[1], "frames": []}
                ]
                event = self._event(errors, origin, private)
                last = event["exception"]["values"][-1]
                place = tuple(
                    (f["filename"], f["lineno"]) for f in last["stacktrace"]["frames"][-1:]
                )
                # Without a place in the code, only the message tells errors apart.
                key = (last["type"], place or last["value"])
                if key in self._seen or len(self._seen) >= MAX_REPORTS:
                    return False
                self._seen.add(key)
                self._client.capture_event(event)
            except Exception as exc:
                log.warning("Sending a crash report failed: %s", type(exc).__name__)
                return False
        log.info("Sending a crash report: %s (%s)", last["type"], origin)
        return True

    def _event(
        self, errors: list[dict[str, Any]], origin: str, private: tuple[str | None, ...]
    ) -> dict[str, Any]:
        scrub = Scrubber()
        return {
            "level": "fatal" if origin in ("app", "previous-session") else "error",
            "platform": "python",
            "exception": {
                "values": [
                    {
                        "type": error["type"],
                        "value": scrub_message(error["value"], private, scrub),
                        "stacktrace": {"frames": error["frames"]},
                    }
                    for error in errors
                ]
            },
            "tags": {"origin": origin, **_versions(self._qt_version)},
            "contexts": {
                "os": {"name": platform.system(), "version": platform.version()},
                "runtime": {"name": "CPython", "version": platform.python_version()},
            },
        }


__all__ = [
    "DSN_ENV",
    "CrashReporter",
    "build_dsn",
    "code_path",
    "is_harmless_fault",
    "parse_traceback",
    "scrub_message",
]
