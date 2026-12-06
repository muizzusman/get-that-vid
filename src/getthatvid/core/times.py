"""Parsing clip times and formatting numbers for display (fixes F05, F14).

* ``parse_time("1:02:03.5")`` -> ``3723.5``. Accepts ``SS``, ``MM:SS`` and
  ``HH:MM:SS``, each with an optional fraction (``.`` or ``,``). Minutes and
  seconds after the first field must be below 60, so ``00:75`` is rejected.
* ``parse_clip(start, end, duration)`` checks a whole range against the video.
* ``format_time`` is the exact inverse of ``parse_time`` (to the millisecond);
  ``format_duration``, ``format_size``, ``format_speed``, ``format_eta``,
  ``format_views`` and ``format_date`` are for display.

Floats are fine everywhere: YouTube durations can be ``212.48``.
"""

from __future__ import annotations

import math
import re
from datetime import date

from getthatvid.core.jobspec import ClipRange

_TIME_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
_INT_RE = re.compile(r"^\d+$")
_DURATION_SLACK = 0.5  # YouTube's duration is rounded; allow ends this far past it


class TimeError(ValueError):
    """A time the user typed can't be used. ``str()`` is a plain sentence."""


# --- parsing ---------------------------------------------------------------------------


def parse_time(text: str) -> float:
    """``"90"``, ``"1:30"``, ``"0:01:30.25"`` -> seconds."""
    raw = text.strip()
    if not raw:
        raise TimeError("Enter a time, like 1:30 or 0:01:30.")
    parts = raw.split(":")
    if len(parts) > 3:
        raise TimeError(f"“{raw}” has too many parts. Use h:mm:ss at most.")
    *whole, last = parts
    if not _TIME_RE.match(last) or not all(_INT_RE.match(p) for p in whole):
        raise TimeError(f"“{raw}” isn't a time. Use numbers like 1:30 or 0:01:30.5.")

    seconds = float(last.replace(",", "."))
    numbers = [int(p) for p in whole]
    if numbers and seconds >= 60:
        raise TimeError(f"“{raw}”: seconds must be below 60.")
    if len(numbers) == 2 and numbers[1] >= 60:
        raise TimeError(f"“{raw}”: minutes must be below 60.")
    total = seconds
    for i, n in enumerate(reversed(numbers), start=1):
        total += n * 60**i
    return total


def parse_clip(start_text: str, end_text: str, duration: float | None) -> ClipRange:
    """A clip from the two boxes in the UI. Empty start = 0, empty end = the end
    of the video. Times past the end are refused (or nudged back if within
    YouTube's rounding)."""
    start = parse_time(start_text) if start_text.strip() else 0.0
    if end_text.strip():
        end = parse_time(end_text)
    elif duration:
        end = float(duration)
    else:
        raise TimeError("Enter an end time; this video's length isn't known.")

    if duration:
        if start >= duration:
            raise TimeError(
                f"The start ({format_time(start)}) is past the end of the video "
                f"({format_duration(duration)})."
            )
        if end > duration + _DURATION_SLACK:
            raise TimeError(
                f"The end ({format_time(end)}) is past the end of the video "
                f"({format_duration(duration)})."
            )
        end = min(end, float(duration))
    if end <= start:
        raise TimeError("The end must be after the start.")
    return ClipRange(start, end)


# --- formatting --------------------------------------------------------------------------


def format_time(seconds: float) -> str:
    """Exact, for clip boxes: ``83`` -> ``"1:23"``, ``3723.5`` -> ``"1:02:03.5"``.

    Keeps up to 3 decimals, so ``parse_time(format_time(x)) == round(x, 3)``.
    """
    if seconds < 0 or not math.isfinite(seconds):
        raise ValueError(f"Not a time: {seconds!r}")
    ms = round(seconds * 1000)
    whole, frac = divmod(ms, 1000)
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    text = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    if frac:
        text += f".{frac:03d}".rstrip("0")
    return text


def format_duration(seconds: float | None) -> str:
    """For display, whole seconds: ``212.48`` -> ``"3:32"``, ``4500`` -> ``"1:15:00"``.

    ``None`` (unknown, or a live stream) -> ``"—"``. This replaces the old
    ``:02d``-on-a-float crash and the ``75:00`` display for long videos (F05).
    """
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    return format_time(round(seconds))


def format_size(num_bytes: float | None) -> str:
    """Like Explorer (1024-based): ``1536`` -> ``"1.5 KB"``, ``0`` -> ``"0 B"``."""
    if num_bytes is None or num_bytes < 0:
        return "—"
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}" if value < 100 else f"{value:.0f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def format_speed(bytes_per_second: float | None) -> str:
    if not bytes_per_second or bytes_per_second < 0:
        return ""
    return f"{format_size(bytes_per_second)}/s"


def format_eta(seconds: float | None) -> str:
    """``65`` -> ``"1:05 left"``; unknown -> ``""``."""
    if seconds is None or seconds < 0 or not math.isfinite(seconds):
        return ""
    return f"{format_duration(seconds)} left"


def format_views(count: int | None) -> str:
    """``1234567`` -> ``"1.2M views"``, ``1`` -> ``"1 view"``."""
    if count is None or count < 0:
        return ""
    if count == 1:
        return "1 view"
    for limit, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if count >= limit:
            value = count / limit
            text = f"{value:.1f}".rstrip("0").rstrip(".") if value < 10 else f"{value:.0f}"
            return f"{text}{suffix} views"
    return f"{count} views"


def format_date(yyyymmdd: str | None) -> str:
    """yt-dlp's ``upload_date``: ``"20240131"`` -> ``"31 Jan 2024"``."""
    if not yyyymmdd or len(yyyymmdd) != 8 or not yyyymmdd.isdigit():
        return ""
    try:
        d = date(int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:]))
    except ValueError:
        return ""
    return f"{d.day} {d:%b %Y}"
