"""Crash logging (sweep_01.md M5.1).

``install_crash_logging(logs_dir)`` makes sure no crash goes unseen:

* an unhandled exception on the main thread (including one raised in a Qt
  slot, which PySide6 hands to ``sys.excepthook``) or on any other thread is
  logged as CRITICAL to the app log, with its traceback;
* a hard crash that Python can't catch (an access violation in Qt or ffmpeg's
  bindings) is written by ``faulthandler`` to ``logs/crash.log``. At the next
  start that file is copied into the app log and emptied, so "Copy
  diagnostics" carries it.

Workers enable ``faulthandler`` on their stderr instead (``core/worker.py``):
the scheduler already keeps a worker's last stderr lines as the error detail.

*on_crash* gets each unhandled exception too, for the opt-in crash reports
(``services/telemetry.py``, M5.2).

No Qt here.
"""

from __future__ import annotations

import faulthandler
import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import IO, Any

CRASH_FILE = "crash.log"
CRASH_LINES = 200  # of an old crash.log copied into the app log

log = logging.getLogger("getthatvid.crash")


@dataclass
class CrashLogging:
    """What ``install_crash_logging`` changed, so ``uninstall()`` can put it back."""

    previous_crash: str | None = None  # what crash.log held at start, if anything
    _excepthook: Any = None
    _threading_hook: Any = None
    _fault_file: IO[str] | None = field(default=None, repr=False)

    def uninstall(self) -> None:
        if self._excepthook is not None:
            sys.excepthook = self._excepthook
            self._excepthook = None
        if self._threading_hook is not None:
            threading.excepthook = self._threading_hook
            self._threading_hook = None
        if self._fault_file is not None:
            faulthandler.disable()
            self._fault_file.close()
            self._fault_file = None


def read_previous_crash(logs_dir: Path, limit: int | None = CRASH_LINES) -> str | None:
    """The text a hard crash left in crash.log last time (its last *limit* lines), or None."""
    try:
        text = (logs_dir / CRASH_FILE).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None
    text = text.strip()
    if not text:
        return None
    lines = text.splitlines()
    if limit is not None and len(lines) > limit:
        lines = [f"(first {len(lines) - limit} lines left out)", *lines[-limit:]]
    return "\n".join(lines)


def install_crash_logging(
    logs_dir: Path | None, on_crash: Callable[[BaseException], object] | None = None
) -> CrashLogging:
    """Log unhandled exceptions and keep hard crashes in *logs_dir*/crash.log.
    Call once, after ``setup_logging``."""
    state = CrashLogging()

    if logs_dir is not None:
        state.previous_crash = read_previous_crash(logs_dir, limit=None)
        if state.previous_crash:
            log.error("The last session crashed:\n%s", read_previous_crash(logs_dir))
        try:
            # "w" empties it: only this session's crash should be in it next time.
            state._fault_file = (logs_dir / CRASH_FILE).open("w", encoding="utf-8")
            faulthandler.enable(file=state._fault_file, all_threads=True)
        except (OSError, ValueError, RuntimeError) as exc:
            log.warning("Can't set up crash.log in %s: %s", logs_dir, exc)
            if state._fault_file is not None:
                state._fault_file.close()
                state._fault_file = None

    def tell(exc: BaseException) -> None:
        if on_crash is None:
            return
        try:
            on_crash(exc)
        except Exception:  # must not hide the crash itself
            log.exception("Handling a crash failed")

    previous_hook = sys.excepthook

    def excepthook(kind: type[BaseException], exc: BaseException, tb: TracebackType | None) -> None:
        if not issubclass(kind, KeyboardInterrupt):
            log.critical("Unhandled error", exc_info=(kind, exc, tb),
                         extra={"fields": {"thread": "main", "error": kind.__name__}})  # fmt: skip
            tell(exc)
        previous_hook(kind, exc, tb)

    previous_threading = threading.excepthook

    def threading_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is not SystemExit:
            name = args.thread.name if args.thread is not None else "?"
            log.critical(
                "Unhandled error in thread %s", name,
                exc_info=(args.exc_type, args.exc_value or args.exc_type(), args.exc_traceback),
                extra={"fields": {"thread": name, "error": args.exc_type.__name__}},
            )  # fmt: skip
            if args.exc_value is not None:
                tell(args.exc_value)
        previous_threading(args)

    state._excepthook = previous_hook
    state._threading_hook = previous_threading
    sys.excepthook = excepthook
    threading.excepthook = threading_hook
    return state


__all__ = [
    "CRASH_FILE",
    "CrashLogging",
    "install_crash_logging",
    "read_previous_crash",
]
