"""Free disk space check (M4.5).

Before a download starts, its size is estimated from YouTube's ``filesize``
(or ``filesize_approx``) with a margin for merging, and compared with the free
space on the destination drive. The options panel warns about it before the
job is queued (the user may go ahead anyway), and the worker checks again
just before downloading, so playlist videos and jobs that waited in the queue
fail early with "Not enough disk space" instead of filling the drive.
"""

from __future__ import annotations

import contextlib
import errno
import math
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from getthatvid.core.times import format_size

MARGIN = 1.1  # merging briefly needs the parts and the merged file side by side


def needed_bytes(size: float | None) -> int | None:
    """Bytes to have free for a download of about *size* bytes."""
    if size is None or size <= 0:
        return None
    return math.ceil(size * MARGIN)


def free_bytes(folder: Path) -> int | None:
    """Free space on *folder*'s drive (the folder may not exist yet); None if unknown."""
    for p in (folder, *folder.parents):
        if p.exists():
            try:
                return shutil.disk_usage(p).free
            except OSError:
                return None
    return None


def drive_name(folder: Path) -> str:
    """The drive letter ("D:"), or the folder itself when it has none."""
    return folder.drive or str(folder)


@dataclass(frozen=True)
class SpaceCheck:
    needed: int  # with the margin
    free: int
    drive: str

    @property
    def ok(self) -> bool:
        return self.free >= self.needed

    @property
    def message(self) -> str:
        return (
            f"Not enough free space on {self.drive}: this needs about "
            f"{format_size(self.needed)} and {format_size(self.free)} is free."
        )


def check_space(
    folder: Path, size: float | None, *, already: int = 0, free: int | None = None
) -> SpaceCheck | None:
    """Compare a download of about *size* bytes with the free space in *folder*.

    *already* is what a resumed download has on disk (it only needs the rest).
    None when the size or the free space isn't known: never block on a guess.
    """
    need = needed_bytes(size)
    have = free_bytes(folder) if free is None else free
    if need is None or have is None:
        return None
    return SpaceCheck(needed=max(0, need - already), free=have, drive=drive_name(folder))


# --- in the worker ------------------------------------------------------------------------


def info_size(info: Mapping[str, Any], clip: tuple[float, float] | None = None) -> float | None:
    """The download size yt-dlp's chosen format(s) say, or None if any is unknown.

    A clip downloads only its part, so the size is scaled to the clip's length.
    """
    formats = info.get("requested_formats") or [info]
    sizes = [f.get("filesize") or f.get("filesize_approx") for f in formats]
    if not sizes or not all(isinstance(s, int | float) and s > 0 for s in sizes):
        return None
    total = float(sum(sizes))
    duration = info.get("duration")
    if clip is not None and isinstance(duration, int | float) and duration > 0:
        total *= min(1.0, max(0.0, clip[1] - clip[0]) / duration)
    return total


def partial_bytes(folder: Path, stem: str) -> int | None:
    """Bytes already on disk for the download named *stem* (its ``.part`` files)."""
    sizes = []
    with contextlib.suppress(OSError):
        for p in folder.glob("*"):
            if p.name.startswith(stem) and (p.suffix in (".part", ".ts") or ".part-" in p.name):
                with contextlib.suppress(OSError):
                    sizes.append(p.stat().st_size)
    return sum(sizes) if sizes else None


class NotEnoughSpace(OSError):
    """Raised before downloading; classified as DISK_FULL."""

    def __init__(self, check: SpaceCheck) -> None:
        super().__init__(errno.ENOSPC, check.message)
        self.check = check


def raise_if_no_space(check: SpaceCheck | None) -> None:
    if check is not None and not check.ok:
        raise NotEnoughSpace(check)


def make_space_pp(folder: Path, stem: str, clip: tuple[float, float] | None) -> Any:
    """A yt-dlp postprocessor that runs after the formats are chosen and before
    anything is downloaded ("before_dl"), and stops the job when the drive
    doesn't have room for it."""
    from yt_dlp.postprocessor.common import PostProcessor

    class DiskSpacePP(PostProcessor):  # type: ignore[misc]
        def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
            if not info.get("is_live"):
                check = check_space(folder, info_size(info, clip),
                                    already=partial_bytes(folder, stem) or 0)  # fmt: skip
                raise_if_no_space(check)
            return [], info

    return DiskSpacePP()


__all__ = [
    "MARGIN",
    "NotEnoughSpace",
    "SpaceCheck",
    "check_space",
    "free_bytes",
    "info_size",
    "make_space_pp",
    "needed_bytes",
    "partial_bytes",
]
