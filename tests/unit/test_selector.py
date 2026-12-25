"""M1.5: the format selector, checked with yt-dlp's own selection logic.

Each case builds a JobSpec, turns it into ``format``/``format_sort`` with
build_selection, then lets a real YoutubeDL pick from a recorded fixture (see
test_options.py for what each fixture contains). Nothing touches the network:
the fixture formats get placeholder URLs and yt-dlp only simulates.
"""

import copy
import json
import re
from functools import cache
from pathlib import Path

import pytest
import yt_dlp

from getthatvid.core.jobspec import (
    AudioOutput,
    CodecChoice,
    Container,
    DownloadMode,
    JobSpec,
)
from getthatvid.core.models import PlaylistEntry
from getthatvid.core.selector import aspect_filter, build_selection, track_filter

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"
IDS = {
    "multi_audio": "8bDRVP9xSfc",
    "hdr_4k60": "LXb3EKWsInQ",
    "short": "YsKxkP_kGbE",
    "bbb_4k_surround": "aqz-KE-bpKQ",
}
V, A, M = DownloadMode.VIDEO, DownloadMode.AUDIO_ONLY, DownloadMode.VIDEO_ONLY


@cache
def _info(name: str) -> dict:
    info = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    for f in info["formats"]:
        f["url"] = f"https://example.invalid/{f['format_id']}"
    info.update(_type="video", extractor="youtube", extractor_key="Youtube")
    return info


def ytdlp_pick(name: str, spec: JobSpec) -> str:
    """The format_id(s) yt-dlp chooses for *spec* from fixture *name*."""
    opts = {"quiet": True, "no_warnings": True, "simulate": True}
    opts |= build_selection(spec).ytdlp_options()
    with yt_dlp.YoutubeDL(opts) as ydl:
        result = ydl.process_video_result(copy.deepcopy(_info(name)), download=False)
    return result["format_id"]


def spec(name: str, **choices) -> JobSpec:
    return JobSpec(video_id=IDS[name], title="t", **choices)


# (fixture, choices, expected format_id(s), why). All picks are direct HTTPS
# formats: YouTube also lists HLS copies (e.g. 628, 312, 270) with a higher
# bitrate, which yt-dlp would otherwise prefer.
CASES = [
    # --- resolution / fps / HDR / codec (D7: plays everywhere) ---
    ("hdr_4k60", {}, "315+140", "best-is-4k-vp9-sdr-with-aac"),
    ("hdr_4k60", {"max_resolution": 1080}, "299+140", "1080p-is-h264"),
    ("hdr_4k60", {"max_resolution": 1440}, "308+140", "1440p-is-vp9"),
    ("hdr_4k60", {"max_resolution": 720, "max_fps": 30}, "136+140", "720p30-h264"),
    # 60 fps exists at 480p only in HDR: SDR 30 fps H.264 wins (plays everywhere).
    ("hdr_4k60", {"max_resolution": 480}, "135+140", "480p-sdr-beats-hdr-60fps"),
    ("hdr_4k60", {"prefer_hdr": True}, "337+140", "hdr-on-request-vp9.2"),
    ("hdr_4k60", {"codec": CodecChoice.AV1}, "701+251", "av1-only-exists-in-hdr"),
    ("hdr_4k60", {"codec": CodecChoice.VP9, "max_resolution": 1080}, "303+251", "vp9-1080"),
    ("hdr_4k60", {"codec": CodecChoice.H264}, "299+140", "h264-caps-at-1080"),
    ("hdr_4k60", {"codec": CodecChoice.HEVC}, "315+140", "no-hevc-falls-back"),
    ("hdr_4k60", {"mode": M, "max_resolution": 1080}, "299", "video-only"),
    # --- audio tracks (F11) ---
    ("multi_audio", {}, "313+140-2", "default-is-original-english"),
    ("multi_audio", {"audio_track": "en.original"}, "313+140-2", "original-explicit"),
    ("multi_audio", {"audio_track": "es.dubbed"}, "313+140-0", "spanish-dub"),
    ("multi_audio", {"audio_track": "pt.dubbed", "max_resolution": 720}, "136+140-1", "pt-720"),
    ("multi_audio", {"audio_track": "pt.dubbed", "codec": CodecChoice.VP9}, "313+251-1", "pt-vp9"),
    ("multi_audio", {"audio_track": "fr.dubbed"}, "313+251-2", "missing-track-falls-back"),
    ("multi_audio", {"mode": A, "audio_track": "en.original"}, "251-2", "audio-only-best"),
    ("multi_audio", {"mode": A, "audio_track": "es.dubbed", "audio_output": AudioOutput.M4A},
     "140-0", "audio-only-m4a-prefers-aac"),
    ("multi_audio", {"mode": A, "audio_track": "es.dubbed", "audio_output": AudioOutput.OPUS,
                     "max_abr": 80}, "250-0", "audio-only-opus-80k"),
    # --- vertical video and aspect ratio ---
    ("short", {}, "137+140", "short-1080p"),
    ("short", {"max_resolution": 720}, "136+140", "short-720p-uses-short-side"),
    ("short", {"aspect": "16:9"}, "137+140", "missing-aspect-falls-back"),
    ("short", {"aspect": "9:16", "codec": CodecChoice.AV1}, "399+251", "aspect-and-codec"),
    # --- surround ---
    ("bbb_4k_surround", {}, "315+258", "surround-aac"),
    ("bbb_4k_surround", {"mode": A}, "258", "audio-only-surround"),
    ("bbb_4k_surround", {"container": Container.MKV, "codec": CodecChoice.AV1}, "401+258",
     "mkv-av1"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "choices", "expected"),
    [pytest.param(n, c, e, id=i) for n, c, e, i in CASES],
)
def test_ytdlp_picks_expected_formats(name, choices, expected):
    assert ytdlp_pick(name, spec(name, **choices)) == expected


@pytest.mark.parametrize("name", list(IDS))
@pytest.mark.parametrize("mode", list(DownloadMode))
@pytest.mark.parametrize("codec", list(CodecChoice))
@pytest.mark.parametrize("max_resolution", [None, 480, 1080])
def test_every_combination_selects_something(name, mode, codec, max_resolution):
    choices = {"mode": mode, "codec": codec, "max_resolution": max_resolution}
    picked = ytdlp_pick(name, spec(name, **choices))
    assert ("+" in picked) == (mode is V)
    if max_resolution and mode is not A:
        fmt = next(f for f in _info(name)["formats"] if f["format_id"] == picked.split("+")[0])
        assert min(fmt["width"], fmt["height"]) <= max_resolution


def test_playlist_selection_never_names_format_ids():
    entry = PlaylistEntry(index=1, id=IDS["multi_audio"], title="t", url="u")
    job = JobSpec.for_entry(entry, playlist_id="PLx", audio_track="es.dubbed", max_resolution=720)
    sel = build_selection(job)
    all_ids = {f["format_id"] for n in IDS for f in _info(n)["formats"]}
    tokens = set(re.findall(r"[\w-]+", sel.format))
    assert not tokens & all_ids
    assert "format_id=" not in sel.format


def test_audio_attached_to_every_video_alternative_and_parenthesized():
    fmt = build_selection(spec("multi_audio", audio_track="es.dubbed", aspect="16:9")).format
    assert fmt.endswith("/b")
    video_alts = fmt.removesuffix("/b")  # drop the final muxed fallback
    for alt in re.split(r"/(?=bv)", video_alts):
        assert re.fullmatch(r"bv[^+]*\+\(ba.*\)", alt), alt


def test_format_sort_contents():
    assert build_selection(spec("short")).format_sort == (
        "res",
        "hdr:sdr",
        "fps",
        "+vcodec:avc",
        "proto",
    )
    explicit = build_selection(spec("short", codec=CodecChoice.VP9, max_resolution=720,
                                    max_fps=30, prefer_hdr=True, max_abr=128))  # fmt: skip
    assert explicit.format_sort == ("res:720", "hdr", "fps:30", "abr:128", "proto")
    assert build_selection(spec("short", mode=A)).format_sort == ("proto",)


def test_selection_is_pure():
    s = spec("multi_audio", audio_track="es.dubbed")
    assert build_selection(s) == build_selection(s)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (None, ""),
        ("main", ""),
        ("es.dubbed", "[language='es'][format_note!*=original][format_note!*=descriptive]"
                      "[format_note!*=dubbed-auto]"),
        ("en.original", "[language='en'][format_note*=original]"),
        ("en-US.descriptive", "[language='en-US'][format_note*=descriptive]"),
        ("de.auto-dubbed", "[language='de'][format_note*=dubbed-auto]"),
    ],
)  # fmt: skip
def test_track_filter(key, expected):
    assert track_filter(key) == expected


def test_aspect_filter():
    assert aspect_filter("16:9") == "[aspect_ratio>=1.724][aspect_ratio<=1.831]"
    assert aspect_filter("2.13:1") == "[aspect_ratio>=2.066][aspect_ratio<=2.194]"
    with pytest.raises(ValueError):
        aspect_filter("wide")
