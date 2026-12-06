"""M1.4: JobSpec is tied to the fetched video (F02) and round-trips as JSON."""

import json
from pathlib import Path

import pytest

from getthatvid.core.jobspec import (
    AudioOutput,
    ClipRange,
    CodecChoice,
    Container,
    DownloadMode,
    JobSpec,
)
from getthatvid.core.models import PlaylistEntry, VideoInfo
from getthatvid.core.options import build_options

FIXTURES = Path(__file__).parent / "fixtures" / "info"
V = "8bDRVP9xSfc"


@pytest.fixture(scope="module")
def info():
    raw = json.loads((FIXTURES / "multi_audio.json").read_text(encoding="utf-8"))
    return VideoInfo.from_info(raw, raw["_source_url"])


@pytest.fixture(scope="module")
def options(info):
    return build_options(info)


def test_url_comes_from_the_fetched_video_not_the_url_box(info):
    # F02: the user fetched video A, then typed video B in the URL box.
    # The spec only ever knows A's ID, so it downloads A.
    spec = JobSpec.for_video(info)
    assert spec.video_id == V
    assert spec.url == f"https://www.youtube.com/watch?v={V}"
    assert spec.title == info.title


def test_rejects_non_ids():
    with pytest.raises(ValueError, match="Not a YouTube video ID"):
        JobSpec(video_id="https://youtu.be/x", title="t")


def test_defaults_are_plays_everywhere():
    spec = JobSpec(video_id=V, title="t")
    assert spec.mode is DownloadMode.VIDEO
    assert spec.codec is CodecChoice.AUTO
    assert spec.prefer_hdr is False
    assert spec.max_resolution is None
    assert spec.audio_output is AudioOutput.ORIGINAL
    assert not spec.from_playlist


def test_for_playlist_entry():
    entry = PlaylistEntry(index=7, id=V, title="Seventh", url="u")
    spec = JobSpec.for_entry(entry, playlist_id="PLx", playlist_title="My list", max_resolution=720)
    assert (spec.playlist_id, spec.playlist_title, spec.playlist_index) == ("PLx", "My list", 7)
    assert spec.from_playlist
    assert spec.max_resolution == 720


def test_subtitle_keys_split_by_kind():
    spec = JobSpec(
        video_id=V,
        title="t",
        subtitles=("manual:en", "manual:pt-BR", "auto:en-orig", "translated:de"),
    )
    assert spec.manual_subtitle_langs == ("en", "pt-BR")
    assert spec.auto_subtitle_langs == ("en-orig", "de")


def test_valid_choices_have_no_problems(info, options):
    spec = JobSpec.for_video(
        info, audio_track="es.dubbed", subtitles=("manual:en", "auto:en-orig"), aspect="16:9"
    )
    assert spec.problems(options) == []


def test_unavailable_choices_reported(info, options):
    spec = JobSpec.for_video(info, audio_track="fr.dubbed", subtitles=("manual:xx",), aspect="4:3")
    problems = spec.problems(options)
    assert any("fr.dubbed" in p for p in problems)
    assert any("manual:xx" in p for p in problems)
    assert any("4:3" in p for p in problems)


def test_embedding_subtitles_in_audio_only_is_a_problem(info, options):
    spec = JobSpec.for_video(info, mode=DownloadMode.AUDIO_ONLY, subtitles=("manual:en",))
    assert any("audio-only" in p for p in spec.problems(options))
    ok = spec.with_changes(embed_subtitles=False)
    assert ok.problems(options) == []


def test_clip_range_validation():
    assert ClipRange(10, 20.5).end == 20.5
    for start, end in ((5, 5), (10, 3), (-1, 4)):
        with pytest.raises(ValueError):
            ClipRange(start, end)


def test_json_round_trip():
    spec = JobSpec(
        video_id=V,
        title="Ünïcode title",
        mode=DownloadMode.AUDIO_ONLY,
        codec=CodecChoice.AV1,
        audio_output=AudioOutput.MP3,
        audio_track="es.dubbed",
        subtitles=("manual:en",),
        clip=ClipRange(1.5, 30),
        playlist_id="PLx",
        playlist_index=3,
    )
    data = json.loads(json.dumps(spec.to_dict()))
    assert data["mode"] == "audio_only"
    assert JobSpec.from_dict(data) == spec


def test_from_dict_ignores_unknown_keys():
    data = JobSpec(video_id=V, title="t").to_dict() | {"future_field": 1}
    assert JobSpec.from_dict(data) == JobSpec(video_id=V, title="t")


def test_h264_in_webm_is_a_problem(info, options):
    spec = JobSpec.for_video(info, codec=CodecChoice.H264, container=Container.WEBM)
    assert any("WebM" in p for p in spec.problems(options))
    assert spec.with_changes(codec=CodecChoice.VP9).problems(options) == []
