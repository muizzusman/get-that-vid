"""Choosing videos from a playlist or channel (sweep_01.md M3.4; fixes F07, D3).

The listing is flat and fast (core.probe.list_playlist): titles, durations and
IDs, no formats. Each picked video becomes its own JobSpec with the **shared**
choice (a Simple preset), and the format is chosen per video at download time,
so one video's formats are never applied to another (F07).

No Qt here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from getthatvid.core.choices import Preset, preset_choices
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import LiveStatus, PlaylistEntry, PlaylistHeader

FOLDER_FIELD = "%(playlist_title)s"
MAX_ENTRIES = 5000  # a channel can have tens of thousands; nobody ticks through more
MIX_LIMIT = 100  # YouTube Mixes ("RD…") never end


def listing_limit(playlist_id: str | None) -> int:
    return MIX_LIMIT if (playlist_id or "").startswith("RD") else MAX_ENTRIES


@dataclass(frozen=True)
class EntryFilter:
    hide_shorts: bool = False
    min_minutes: float | None = None  # only videos longer than this
    title_contains: str = ""

    def matches(self, entry: PlaylistEntry) -> bool:
        if self.hide_shorts and entry.is_short:
            return False
        # Unknown length (often a live or upcoming video) doesn't pass a
        # "longer than" filter: we can't tell.
        if self.min_minutes is not None and (
            entry.duration is None or entry.duration <= self.min_minutes * 60
        ):
            return False
        needle = self.title_contains.strip().casefold()
        return not needle or needle in entry.title.casefold()


def can_download(entry: PlaylistEntry) -> bool:
    """Private, deleted and members-only videos, and streams that haven't
    started, can't be downloaded."""
    return not entry.is_unavailable and entry.live_status is not LiveStatus.IS_UPCOMING


def why_not(entry: PlaylistEntry) -> str:
    if entry.problem:
        return entry.problem
    if entry.title == "[Deleted video]":
        return "Deleted"
    if entry.is_unavailable:
        return "Private or members only"
    if entry.live_status is LiveStatus.IS_UPCOMING:
        return "Hasn't started yet"
    return ""


def folder_template(base_template: str) -> str:
    """The user's usual name, inside a folder named after the playlist."""
    base = base_template.strip() or "%(title)s [%(id)s]"
    if base.startswith(FOLDER_FIELD + "/"):
        return base
    return f"{FOLDER_FIELD}/{base}"


def build_jobs(
    header: PlaylistHeader,
    entries: Iterable[PlaylistEntry],
    preset: Preset,
    *,
    subfolder: bool,
    base_template: str,
) -> list[JobSpec]:
    """One job per entry, in listing order, skipping what can't be downloaded."""
    choices = preset_choices(preset)
    filename = folder_template(base_template) if subfolder else None
    return [
        JobSpec.for_entry(
            entry,
            playlist_id=header.id or None,
            playlist_title=header.title or None,  # dropped links have no list name
            filename=filename,
            **choices,
        )
        for entry in entries
        if can_download(entry)
    ]


def total_duration(entries: Iterable[PlaylistEntry]) -> float | None:
    """Sum of known lengths, or None when none are known."""
    known = [e.duration for e in entries if e.duration]
    return sum(known) if known else None


__all__ = [
    "MAX_ENTRIES",
    "MIX_LIMIT",
    "EntryFilter",
    "build_jobs",
    "can_download",
    "folder_template",
    "listing_limit",
    "total_duration",
    "why_not",
]
