"""M3.4: playlist filters and one job per picked video (no Qt)."""

import pytest

from getthatvid.core.choices import Preset
from getthatvid.core.jobspec import AudioOutput, DownloadMode
from getthatvid.core.models import LiveStatus, PlaylistEntry, PlaylistHeader
from getthatvid.core.picker import (
    MAX_ENTRIES,
    MIX_LIMIT,
    EntryFilter,
    build_jobs,
    can_download,
    folder_template,
    listing_limit,
    total_duration,
    why_not,
)


def entry(n: int, title: str = "", duration: float | None = 300, **kw) -> PlaylistEntry:
    vid = f"vid{n:08d}"
    return PlaylistEntry(
        index=n,
        id=vid,
        title=title or f"Video {n}",
        url=f"https://www.youtube.com/watch?v={vid}",
        duration=duration,
        **kw,
    )


HEADER = PlaylistHeader(id="PLx", title="My list", url="https://www.youtube.com/playlist?list=PLx")


@pytest.mark.parametrize(
    ("flt", "e", "ok"),
    [
        (EntryFilter(), entry(1), True),
        (EntryFilter(hide_shorts=True), entry(1, is_short=True), False),
        (EntryFilter(hide_shorts=True), entry(1), True),
        (EntryFilter(min_minutes=5), entry(1, duration=301), True),
        (EntryFilter(min_minutes=5), entry(1, duration=300), False),  # "longer than"
        (EntryFilter(min_minutes=5), entry(1, duration=None), False),  # can't tell
        (EntryFilter(title_contains="  PART 2 "), entry(1, "Tutorial - part 2: Icing"), True),
        (EntryFilter(title_contains="part 3"), entry(1, "Tutorial - part 2"), False),
        (
            EntryFilter(hide_shorts=True, min_minutes=1, title_contains="a"),
            entry(1, "a", duration=120),
            True,
        ),
    ],
)
def test_entry_filter(flt, e, ok):
    assert flt.matches(e) is ok


def test_what_cant_be_downloaded():
    assert can_download(entry(1)) and why_not(entry(1)) == ""
    deleted = entry(2, "[Deleted video]")
    private = entry(3, "[Private video]")
    members = entry(4, availability="subscriber_only")
    upcoming = entry(5, live_status=LiveStatus.IS_UPCOMING)
    live = entry(6, live_status=LiveStatus.IS_LIVE)
    hidden = "Private or members only"
    assert [why_not(e) for e in (deleted, private, members, upcoming)] == [
        "Deleted", hidden, hidden, "Hasn't started yet"]  # fmt: skip
    assert not any(can_download(e) for e in (deleted, private, members, upcoming))
    assert can_download(live)


def test_folder_template():
    assert folder_template("%(title)s [%(id)s]") == "%(playlist_title)s/%(title)s [%(id)s]"
    assert folder_template("") == "%(playlist_title)s/%(title)s [%(id)s]"
    already = "%(playlist_title)s/%(playlist_index)02d - %(title)s"
    assert folder_template(already) == already


def test_build_jobs_one_per_video_with_the_shared_choice():
    entries = [entry(1), entry(2, "[Private video]"), entry(3)]
    jobs = build_jobs(HEADER, entries, Preset.P720, subfolder=True, base_template="%(title)s")
    assert [j.video_id for j in jobs] == ["vid00000001", "vid00000003"]  # private skipped
    first = jobs[0]
    assert (first.playlist_id, first.playlist_title, first.playlist_index) == ("PLx", "My list", 1)
    assert first.from_playlist and first.max_resolution == 720
    assert first.filename == "%(playlist_title)s/%(title)s"
    # No format, track or subtitle IDs: each video picks its own at download time (F07).
    assert first.audio_track is None and first.subtitles == ()


def test_build_jobs_audio_and_no_subfolder():
    jobs = build_jobs(HEADER, [entry(1)], Preset.MP3, subfolder=False, base_template="x")
    (job,) = jobs
    assert (job.mode, job.audio_output) == (DownloadMode.AUDIO_ONLY, AudioOutput.MP3)
    assert job.filename is None  # the usual name from settings


def test_build_jobs_without_a_playlist_id():
    channel = PlaylistHeader(id="", title="Some channel - Videos", url="u")
    (job,) = build_jobs(channel, [entry(1)], Preset.BEST, subfolder=True, base_template="")
    assert job.playlist_id is None and job.playlist_title == "Some channel - Videos"


def test_listing_limits():
    assert listing_limit("RDdQw4w9WgXcQ") == MIX_LIMIT
    assert listing_limit("PLabc") == MAX_ENTRIES
    assert listing_limit(None) == MAX_ENTRIES


def test_total_duration():
    assert (
        total_duration([entry(1, duration=60), entry(2, duration=None), entry(3, duration=30)])
        == 90
    )
    assert total_duration([entry(1, duration=None)]) is None
    assert total_duration([]) is None
