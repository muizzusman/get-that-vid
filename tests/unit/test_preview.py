"""M3.2: what the preview card shows (no Qt)."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from getthatvid.core.models import LiveStatus, VideoInfo
from getthatvid.core.options import SubtitleKind, build_options
from getthatvid.core.preview import Tone, badges, describe, thumbnail_candidates

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"


def load(name: str) -> VideoInfo:
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return VideoInfo.from_info(raw, raw["_source_url"])


def labels(info, options=None):
    return [b.label for b in badges(info, options)]


def plain(**kw) -> VideoInfo:
    base = {"id": "dQw4w9WgXcQ", "title": "T", "source_url": "u", "webpage_url": "u"}
    return VideoInfo(**(base | kw))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("hdr_4k60", {"4K", "HDR"}),
        ("bbb_4k_surround", {"4K"}),
        ("short", {"Short"}),
    ],
)
def test_fixture_badges(name, expected):
    info = load(name)
    assert expected <= set(labels(info, build_options(info)))


def test_multi_audio_badge_counts_and_names_tracks():
    info = load("multi_audio")
    options = build_options(info)
    (badge,) = [b for b in badges(info, options) if "audio tracks" in b.label]
    assert badge.label == f"{len(options.audio_tracks)} audio tracks"
    assert options.audio_tracks[0].label in badge.tooltip


@pytest.mark.parametrize("name", ["hdr_4k60", "bbb_4k_surround", "short", "multi_audio"])
def test_cc_badge_only_for_real_subtitles(name):
    info = load(name)
    options = build_options(info)
    assert ("CC" in labels(info, options)) == bool(options.subtitles_of(SubtitleKind.MANUAL))


def test_no_options_no_format_badges():
    info = load("hdr_4k60")
    assert not {"4K", "HDR"} & set(labels(info))


def test_live_upcoming_and_age_badges():
    live = badges(plain(live_status=LiveStatus.IS_LIVE))
    assert live[0].label == "LIVE" and live[0].tone is Tone.LIVE
    assert labels(plain(live_status=LiveStatus.IS_UPCOMING)) == ["Upcoming"]
    assert labels(plain(live_status=LiveStatus.WAS_LIVE)) == ["Was live"]
    aged = badges(plain(age_limit=18))
    assert aged[0].label == "18+" and aged[0].tone is Tone.WARNING
    assert labels(plain()) == []


def test_describe_text():
    p = describe(plain(title="My video", channel="Blender", duration=4500.4,
                       view_count=1_234_567, upload_date="20240131"))  # fmt: skip
    assert (p.title, p.channel, p.duration) == ("My video", "Blender", "1:15:00")
    assert p.meta == "1.2M views · 31 Jan 2024"


def test_describe_live_and_missing_fields():
    assert describe(plain(live_status=LiveStatus.IS_LIVE, duration=None)).duration == "LIVE"
    assert describe(plain(live_status=LiveStatus.IS_UPCOMING, duration=60)).duration == ""
    p = describe(plain())
    assert (p.channel, p.duration, p.meta) == ("", "", "")
    assert describe(plain(view_count=5)).meta == "5 views"


def test_thumbnail_candidates_best_first_with_safe_fallback():
    info = plain(
        thumbnail="https://i.ytimg.com/vi/x/maxresdefault.jpg",
        raw={"thumbnails": [
            {"url": "https://i.ytimg.com/vi/x/default.jpg", "width": 120, "preference": -10},
            {"url": "https://i.ytimg.com/vi/x/sddefault.jpg", "width": 640, "preference": -5},
            {"url": "https://i.ytimg.com/vi/x/maxresdefault.jpg", "width": 1280, "preference": 0},
            {"url": "https://i.ytimg.com/vi_webp/x/hq720.webp", "width": 1280, "preference": -1},
        ]},
    )  # fmt: skip
    assert thumbnail_candidates(info) == [
        "https://i.ytimg.com/vi/x/maxresdefault.jpg",
        "https://i.ytimg.com/vi_webp/x/hq720.webp",
        "https://i.ytimg.com/vi/x/sddefault.jpg",
        "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
    ]


def test_thumbnail_candidates_without_any_listed():
    assert thumbnail_candidates(plain()) == ["https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"]
    hq = "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"
    assert thumbnail_candidates(replace(plain(), thumbnail=hq)) == [hq]  # no duplicate
