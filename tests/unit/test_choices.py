"""M3.3: Simple presets, the plan line and the storyboard lookup (no Qt)."""

import json
from functools import cache
from pathlib import Path

import pytest

from getthatvid.core.choices import (
    Preset,
    available_presets,
    plan,
    preset_spec,
    storyboard_frame,
)
from getthatvid.core.jobspec import (
    AudioOutput,
    ClipRange,
    CodecChoice,
    Container,
    DownloadMode,
    JobSpec,
    SubtitleFormat,
)
from getthatvid.core.models import VideoInfo
from getthatvid.core.options import SubtitleKind, VideoOptions, build_options

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"
P = Preset


@cache
def load(name: str) -> tuple[VideoInfo, VideoOptions]:
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    for f in raw["formats"]:  # trimmed fixtures have no URLs; the chooser wants one
        f["url"] = f"https://example.invalid/{f['format_id']}"
    info = VideoInfo.from_info(raw, raw["_source_url"])
    return info, build_options(info)


# --- presets ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("hdr_4k60", [P.BEST, P.P1080, P.P720, P.P480, P.MP3, P.M4A]),
        # A 1080p Short: "1080p" would just repeat "Best".
        ("short", [P.BEST, P.P720, P.P480, P.MP3, P.M4A]),
    ],
)
def test_available_presets(name, expected):
    _, options = load(name)
    assert available_presets(options) == expected


def test_presets_without_video_or_audio():
    _, options = load("short")
    audio_only = VideoOptions(**{**options.__dict__, "video_formats": (), "resolutions": ()})
    assert available_presets(audio_only) == [P.MP3, P.M4A]
    nothing = VideoOptions(**{**audio_only.__dict__, "audio_formats": ()})
    assert available_presets(nothing) == []


def test_preset_specs_come_from_the_fetched_video():
    info, _ = load("hdr_4k60")
    best = preset_spec(P.BEST, info)
    assert best == JobSpec(video_id=info.id, title=info.title)  # plays-everywhere defaults
    assert best.url == f"https://www.youtube.com/watch?v={info.id}"  # F02: from the ID
    assert preset_spec(P.P720, info).max_resolution == 720
    mp3 = preset_spec(P.MP3, info)
    assert (mp3.mode, mp3.audio_output) == (DownloadMode.AUDIO_ONLY, AudioOutput.MP3)
    m4a = preset_spec(P.M4A, info)
    assert (m4a.mode, m4a.audio_output) == (DownloadMode.AUDIO_ONLY, AudioOutput.M4A)
    assert not mp3.embed_subtitles  # an audio file can't hold subtitles


# --- plan line --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("preset", "headline"),
    [
        (P.BEST, "2160p · VP9 · MP4 · no re-encode"),
        (P.P1080, "1080p · H.264 · MP4 · no re-encode"),
        (P.P480, "480p · H.264 · MP4 · no re-encode"),  # SDR beats HDR 60 fps
        (P.MP3, "Audio · Opus 133 kbps → MP3"),
        (P.M4A, "Audio · AAC 129 kbps · no re-encode"),
    ],
)
def test_plan_headline_for_presets(preset, headline):
    info, options = load("hdr_4k60")
    p = plan(preset_spec(preset, info), info, options)
    assert p.headline == headline
    assert p.size.startswith("about ") and p.ok
    assert p.text().startswith(f"{headline} · about ")


def test_plan_size_scales_with_the_clip():
    info, options = load("hdr_4k60")
    full = plan(preset_spec(P.P720, info), info, options)
    clip = plan(preset_spec(P.P720, info).with_changes(clip=ClipRange(0, info.duration / 2)),
                info, options)  # fmt: skip
    as_mb = lambda p: float(p.size.split()[1])  # noqa: E731
    assert as_mb(clip) == pytest.approx(as_mb(full) / 2, rel=0.05)
    assert clip.details[0].startswith("Only 0:00–")


def test_plan_details_subtitles_tracks_and_name():
    info, options = load("multi_audio")
    manual = [t.key for t in options.subtitles_of(SubtitleKind.MANUAL)]
    base = preset_spec(P.BEST, info)
    embedded = plan(base.with_changes(subtitles=tuple(manual[:2])), info, options)
    assert any(d.startswith("Subtitles in the file: ") for d in embedded.details)
    separate = plan(
        base.with_changes(subtitles=tuple(manual), embed_subtitles=False,
                          subtitle_format=SubtitleFormat.VTT),
        info, options,
    )  # fmt: skip
    line = next(d for d in separate.details if d.startswith("Subtitles"))
    assert line.startswith("Subtitles as separate VTT files: ")
    if len(manual) > 3:
        assert line.endswith(f"and {len(manual) - 3} more")

    default = options.default_audio_track
    other = next(t for t in options.audio_tracks if t.key != default.key)
    assert not plan(base.with_changes(audio_track=default.key), info, options).details
    dubbed = plan(base.with_changes(audio_track=other.key), info, options)
    assert f"Audio: {other.label}" in dubbed.details

    named = plan(base.with_changes(filename="%(channel)s - %(title)s"), info, options)
    assert "Named from: %(channel)s - %(title)s" in named.details


def test_plan_reports_what_wont_work():
    info, options = load("hdr_4k60")
    bad = preset_spec(P.BEST, info).with_changes(codec=CodecChoice.H264, container=Container.WEBM)
    p = plan(bad, info, options)
    assert not p.ok and "WebM" in p.problems[0]


def test_plan_without_formats_still_says_something():
    info, options = load("short")
    bare = VideoInfo(**{**info.__dict__, "raw": {"id": info.id}})
    assert plan(preset_spec(P.BEST, bare), bare, options).headline == "Best available · MP4"
    assert plan(preset_spec(P.MP3, bare), bare, options).headline == "Audio · MP3"
    assert plan(preset_spec(P.BEST, bare), bare, options).size == ""


# --- storyboard -------------------------------------------------------------------------


def _with_storyboard(**board) -> VideoInfo:
    info, _ = load("short")
    sb = {
        "format_id": "sb0",
        "format_note": "storyboard",
        "width": 320,
        "height": 180,
        "rows": 3,
        "columns": 3,
        "fps": 0.2,  # a tile every 5 s, 45 s per sheet
        "fragments": [
            {"url": "https://i.ytimg.com/sb/M0.jpg", "duration": 45.0},
            {"url": "https://i.ytimg.com/sb/M1.jpg", "duration": 45.0},
            {"url": "https://i.ytimg.com/sb/M2.jpg", "duration": 10.0},  # 2 tiles
        ],
    } | board
    small = {**sb, "format_id": "sb1", "width": 80, "height": 45}
    raw = {**info.raw, "formats": [small, sb]}
    return VideoInfo(**{**info.__dict__, "raw": raw})


@pytest.mark.parametrize(
    ("t", "url", "x", "y"),
    [
        (0, "M0", 0, 0),
        (-3, "M0", 0, 0),
        (12, "M0", 640, 0),  # tile 2
        (30, "M0", 0, 360),  # tile 6
        (44.9, "M0", 640, 360),  # tile 8, the sheet's last
        (50, "M1", 320, 0),  # second sheet, tile 1
        (96, "M2", 320, 0),  # last sheet, tile 1
        (5000, "M2", 640, 360),  # past the end: the last sheet, clamped
    ],
)
def test_storyboard_frame(t, url, x, y):
    frame = storyboard_frame(_with_storyboard(), t)
    assert frame is not None
    assert frame.url.endswith(f"/{url}.jpg")
    assert (frame.x, frame.y, frame.width, frame.height) == (x, y, 320, 180)  # sharpest board


def test_storyboard_without_fps_uses_the_sheet_length_and_base_url():
    info = _with_storyboard(
        fps=None,
        url="https://i.ytimg.com/sb/",
        fragments=[{"path": "M0.jpg", "duration": 90.0}, {"path": "M1.jpg", "duration": 90.0}],
    )
    frame = storyboard_frame(info, 95)  # 10 s a tile; second sheet, tile 0
    assert frame is not None and frame.url == "https://i.ytimg.com/sb/M1.jpg"
    assert (frame.x, frame.y) == (0, 0)


def test_no_storyboard():
    info, _ = load("short")  # the trimmed fixture's storyboards have no tile grid
    assert storyboard_frame(info, 10) is None


# --- JobSpec ----------------------------------------------------------------------------


def test_subtitle_format_round_trips():
    spec = JobSpec(video_id="dQw4w9WgXcQ", title="t", subtitle_format=SubtitleFormat.VTT)
    data = spec.to_dict()
    assert data["subtitle_format"] == "vtt"
    assert JobSpec.from_dict(data) == spec
    del data["subtitle_format"]  # written before M3.3
    assert JobSpec.from_dict(data).subtitle_format is SubtitleFormat.SRT
