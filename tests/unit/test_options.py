"""M1.4: option lists built from real (recorded) YouTube responses.

Fixtures in tests/fixtures/info/ were recorded with scripts/record_fixture.py:
  multi_audio      8bDRVP9xSfc  English original + Spanish/Portuguese dubs,
                                12 manual subtitle languages, 158 auto
  hdr_4k60         LXb3EKWsInQ  2160p60 HDR10, no language info on audio
  short            YsKxkP_kGbE  1080x1920 Short, single-language audio
  bbb_4k_surround  aqz-KE-bpKQ  4K60, 5.1 surround (AC-3, E-AC-3, AAC 6ch)
"""

import json
from pathlib import Path

import pytest

from getthatvid.core.models import VideoInfo
from getthatvid.core.options import (
    AudioCodec,
    SubtitleKind,
    TrackKind,
    VideoCodec,
    aspect_label,
    audio_codec,
    build_options,
    video_codec,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"


def load(name: str) -> VideoInfo:
    raw = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return VideoInfo.from_info(raw, raw["_source_url"])


@pytest.fixture(scope="module")
def multi():
    return build_options(load("multi_audio"))


@pytest.fixture(scope="module")
def hdr():
    return build_options(load("hdr_4k60"))


@pytest.fixture(scope="module")
def short():
    return build_options(load("short"))


@pytest.fixture(scope="module")
def surround():
    return build_options(load("bbb_4k_surround"))


# --- audio tracks (F11) -------------------------------------------------------


def test_multi_audio_tracks_have_unique_keys_and_clear_labels(multi):
    assert [(t.key, t.label) for t in multi.audio_tracks] == [
        ("en.original", "English (original)"),
        ("pt.dubbed", "Portuguese (dubbed)"),
        ("es.dubbed", "Spanish (dubbed)"),
    ]
    assert multi.default_audio_track.key == "en.original"
    assert multi.default_audio_track.is_default
    assert multi.has_multiple_audio_tracks


def test_every_audio_format_belongs_to_a_real_track(multi):
    keys = {t.key for t in multi.audio_tracks}
    assert {a.track_key for a in multi.audio_formats} <= keys
    by_track = {k: [a for a in multi.audio_formats if a.track_key == k] for k in keys}
    assert all(by_track.values())  # no empty tracks


def test_muxed_360p_joins_original_track_not_its_own(multi):
    fmt18 = next(a for a in multi.audio_formats if a.format_id == "18")
    assert fmt18.has_video and fmt18.track_key == "en.original"
    assert "360p (dubbed)" not in [t.label for t in multi.audio_tracks]


def test_drc_variants_marked_and_sorted_after_normal(multi):
    drc = [a for a in multi.audio_formats if a.is_drc]
    assert drc and all("drc" in a.format_id for a in drc)
    audio_only = [a for a in multi.audio_formats if not a.has_video]
    first_drc = next(i for i, a in enumerate(audio_only) if a.is_drc)
    assert all(not a.is_drc for a in audio_only[:first_drc])


def test_single_language_short_is_one_main_track(short):
    assert [(t.key, t.label, t.kind) for t in short.audio_tracks] == [
        ("main", "English", TrackKind.MAIN)
    ]


def test_no_language_info_is_one_default_track(hdr):
    assert [(t.key, t.label) for t in hdr.audio_tracks] == [("main", "Default")]
    assert not hdr.has_multiple_audio_tracks


def test_surround_audio_detected(surround):
    assert surround.max_audio_channels == 6
    codecs = {a.codec for a in surround.audio_formats if (a.channels or 0) == 6}
    assert {AudioCodec.AC3, AudioCodec.EAC3, AudioCodec.AAC} <= codecs


def test_audio_bitrates_from_default_track_without_drc(multi):
    assert multi.audio_bitrates[0] == 129
    assert multi.audio_bitrates == tuple(sorted(multi.audio_bitrates, reverse=True))


# --- video ----------------------------------------------------------------------


def test_hdr_4k60_video_options(hdr):
    assert hdr.resolutions[0] == 2160
    assert hdr.fps_values[0] == 60
    assert hdr.hdr_available
    assert hdr.aspect_ratios == ("16:9",)
    assert hdr.video_codecs == (VideoCodec.H264, VideoCodec.VP9, VideoCodec.AV1)
    best = hdr.video_formats[0]
    assert (best.resolution, best.fps) == (2160, 60.0)
    hdr_ids = {v.format_id for v in hdr.video_formats if v.is_hdr}
    assert {"337", "701"} <= hdr_ids  # VP9.2 and AV1 HDR10 at 2160p


def test_h264_tops_out_at_1080p_on_youtube(hdr):
    # The fact behind audit finding F08: no H.264 above 1080p.
    h264 = [v.resolution for v in hdr.video_formats if v.codec is VideoCodec.H264]
    assert max(h264) == 1080


def test_short_resolution_uses_short_side(short):
    assert short.resolutions[0] == 1080  # 1080x1920 is "1080p", not 1920p
    assert short.aspect_ratios == ("9:16",)
    assert short.video_formats[0].is_vertical


def test_storyboards_excluded(multi):
    assert not any(v.format_id.startswith("sb") for v in multi.video_formats)


def test_video_formats_sorted_best_first(hdr):
    keys = [(v.resolution or 0, v.fps or 0) for v in hdr.video_formats]
    assert keys == sorted(keys, reverse=True)


# --- subtitles (F15) --------------------------------------------------------------


def test_subtitles_grouped_manual_auto_translated(multi):
    kinds = [s.kind for s in multi.subtitles]
    assert kinds == sorted(kinds, key=[SubtitleKind.MANUAL, SubtitleKind.AUTO,
                                       SubtitleKind.TRANSLATED].index)  # fmt: skip
    assert len(multi.subtitles_of(SubtitleKind.MANUAL)) == 12
    assert [s.label for s in multi.subtitles_of(SubtitleKind.AUTO)] == ["English (auto-generated)"]
    assert len(multi.subtitles_of(SubtitleKind.TRANSLATED)) == 156
    assert multi.original_language == "en"


def test_auto_original_uses_exact_code_and_is_not_duplicated(multi):
    auto = multi.subtitles_of(SubtitleKind.AUTO)
    assert [s.lang for s in auto] == ["en-orig"]
    translated_langs = {s.lang for s in multi.subtitles_of(SubtitleKind.TRANSLATED)}
    assert "en" not in translated_langs  # same ASR track as en-orig


def test_manual_and_auto_same_language_have_distinct_keys(multi):
    keys = [s.key for s in multi.subtitles]
    assert len(keys) == len(set(keys))
    assert multi.subtitle("manual:en").name == "English"
    assert multi.subtitle("auto:en-orig").name == "English"


def test_every_subtitle_has_a_real_name(multi, short):
    for opts in (multi, short):
        unnamed = [s.lang for s in opts.subtitles if s.name == s.lang]
        assert unnamed == []


def test_subtitle_search(multi):
    assert [s.key for s in multi.search_subtitles("port")] == [
        "manual:pt-BR",
        "translated:pt",
        "translated:pt-BR",
        "translated:pt-PT",
    ]
    assert [s.key for s in multi.search_subtitles("ZH-HANS")] == ["translated:zh-Hans"]
    assert multi.search_subtitles("   ") == multi.subtitles


def test_subtitle_formats_listed(multi):
    assert "vtt" in multi.subtitle("manual:en").exts
    assert "srt" in multi.subtitle("auto:en-orig").exts


def test_no_subtitles(hdr):
    assert hdr.subtitles == ()
    assert hdr.original_language is None


# --- helpers and synthetic edge cases ---------------------------------------------


@pytest.mark.parametrize(
    ("vcodec", "expected"),
    [
        ("avc1.64002A", VideoCodec.H264),
        ("vp09.00.51.08", VideoCodec.VP9),
        ("vp9.2", VideoCodec.VP9),
        ("av01.0.13M.10", VideoCodec.AV1),
        ("hev1.1.6.L93", VideoCodec.HEVC),
        ("vp8", VideoCodec.OTHER),
        (None, VideoCodec.OTHER),
    ],
)
def test_video_codec(vcodec, expected):
    assert video_codec(vcodec) is expected


@pytest.mark.parametrize(
    ("acodec", "expected"),
    [
        ("mp4a.40.2", AudioCodec.AAC),
        ("mp4a.40.34", AudioCodec.MP3),
        ("opus", AudioCodec.OPUS),
        ("ac-3", AudioCodec.AC3),
        ("ec-3", AudioCodec.EAC3),
        ("iamf.001.001.Opus", AudioCodec.IAMF),
        ("weird", AudioCodec.OTHER),
    ],
)
def test_audio_codec(acodec, expected):
    assert audio_codec(acodec) is expected


@pytest.mark.parametrize(
    ("w", "h", "label"),
    [
        (1920, 1080, "16:9"),
        (1080, 1920, "9:16"),
        (1440, 1080, "4:3"),
        (1080, 1080, "1:1"),
        (2560, 1080, "21:9"),
        (1920, 804, "21:9"),  # 2.39 cinemascope is within 3% of 21:9
        (1920, 900, "2.13:1"),
        (None, 1080, None),
    ],
)
def test_aspect_label(w, h, label):
    assert aspect_label(w, h) == label


def fmt(fid, **kw):
    base = {"format_id": fid, "ext": "webm", "protocol": "https", "vcodec": "none"}
    base.update(kw)
    return base


def test_iamf_drm_and_storyboards_dropped():
    opts = build_options(
        {
            "formats": [
                fmt("773", acodec="iamf.001.001.Opus", abr=500),
                fmt("251", acodec="opus", abr=130),
                fmt("999", acodec="opus", abr=999, has_drm=True),
                fmt("sb0", vcodec="images", protocol="mhtml"),
                fmt("137", vcodec="avc1.640028", acodec="none", width=1920, height=1080),
            ]
        }
    )
    assert [a.format_id for a in opts.audio_formats] == ["251"]
    assert [v.format_id for v in opts.video_formats] == ["137"]


def test_auto_dubbed_and_descriptive_tracks():
    opts = build_options(
        {
            "formats": [
                fmt("251-0", acodec="opus", abr=130, language="en",
                    language_preference=10, format_note="English original (default), medium"),
                fmt("251-1", acodec="opus", abr=130, language="de",
                    format_note="German dubbed-auto, medium"),
                fmt("251-2", acodec="opus", abr=130, language="en-US",
                    format_note="English (US) descriptive, medium"),
            ]
        }
    )  # fmt: skip
    assert [(t.key, t.label, t.kind) for t in opts.audio_tracks] == [
        ("en.original", "English (original)", TrackKind.ORIGINAL),
        ("en-US.descriptive", "English (US) (audio description)", TrackKind.DESCRIPTIVE),
        ("de.auto-dubbed", "German (auto-dubbed)", TrackKind.AUTO_DUBBED),
    ]


def test_duplicate_track_labels_get_disambiguated():
    opts = build_options(
        {
            "formats": [
                fmt("a", acodec="opus", language="en", format_note="English original (default)"),
                fmt("b", acodec="opus", language="pt-BR", format_note="Portuguese"),
                fmt("c", acodec="opus", language="pt-PT", format_note="Portuguese"),
            ]
        }
    )
    labels = [t.label for t in opts.audio_tracks]
    assert len(labels) == len(set(labels))
    assert "Portuguese (dubbed) [pt-BR]" in labels


def test_empty_info_gives_empty_options():
    opts = build_options({})
    assert opts.video_formats == () and opts.audio_tracks == () and opts.subtitles == ()
    assert opts.default_audio_track is None
    assert opts.max_audio_channels == 0
