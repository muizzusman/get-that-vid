"""M1.6 integration: EnsureOutputPP on real (tiny, generated) media files.

Each clip is one second of ffmpeg test pattern and tones, so the whole module
runs in a few seconds. ffprobe then checks the codecs and container. Skipped
when ffmpeg isn't installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yt_dlp

from getthatvid.core.binaries import find_binaries
from getthatvid.core.jobspec import AudioOutput, CodecChoice, Container, DownloadMode, JobSpec
from getthatvid.core.options import VideoCodec
from getthatvid.core.output import VIDEO_ENCODERS, audio_postprocessor, plan_conversion
from getthatvid.core.postprocess import EnsureOutputPP, best_encoder, encoder_works

_bins = find_binaries(probe_versions=False)
FFMPEG = str(_bins.ffmpeg.path) if _bins.ffmpeg else None
FFPROBE = str(_bins.ffprobe.path) if _bins.ffprobe else None
pytestmark = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not found")

V = "LXb3EKWsInQ"
VIDEO_IN = ["-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=1"]
TONE = ["-f", "lavfi", "-i", "sine=f=440:d=1"]
TONE2 = ["-f", "lavfi", "-i", "sine=f=660:d=1"]


def ffmpeg(*args: str) -> None:
    subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


def probe(path: Path) -> dict:
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-show_streams", "-show_format", "-show_chapters",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return json.loads(out)


def codecs(info: dict, kind: str) -> list[str]:
    return [
        s["codec_name"]
        for s in info["streams"]
        if s["codec_type"] == kind and not s.get("disposition", {}).get("attached_pic")
    ]


def has_encoder(name: str) -> bool:
    enc = next(e for encs in VIDEO_ENCODERS.values() for e in encs if e.name == name)
    return encoder_works(FFMPEG, enc)


@pytest.fixture(scope="module")
def samples(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("samples")
    ffmpeg(
        *VIDEO_IN,
        *TONE,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        str(d / "h264_aac.mp4"),
    )
    ffmpeg(
        *VIDEO_IN,
        *TONE,
        "-c:v",
        "libvpx-vp9",
        "-deadline",
        "realtime",
        "-cpu-used",
        "8",
        "-c:a",
        "libopus",
        "-shortest",
        str(d / "vp9_opus.webm"),
    )
    if has_encoder("libsvtav1"):
        ffmpeg(
            *VIDEO_IN,
            *TONE,
            "-c:v",
            "libsvtav1",
            "-preset",
            "12",
            "-c:a",
            "libopus",
            "-shortest",
            str(d / "av1_opus.webm"),
        )
    # Two audio tracks, a subtitle and chapters, like a dubbed video with captions.
    (d / "subs.srt").write_text("1\n00:00:00,000 --> 00:00:00,900\nHello\n", encoding="utf-8")
    (d / "chapters.txt").write_text(
        ";FFMETADATA1\ntitle=Sample\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=500\ntitle=One\n"
        "[CHAPTER]\nTIMEBASE=1/1000\nSTART=500\nEND=1000\ntitle=Two\n",
        encoding="utf-8",
    )
    ffmpeg(*VIDEO_IN, *TONE, *TONE2, "-i", str(d / "subs.srt"), "-i", str(d / "chapters.txt"),
           "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-map_metadata", "4",
           "-map_chapters", "4", "-c:v", "libvpx-vp9", "-deadline", "realtime",
           "-cpu-used", "8", "-c:a", "libopus", "-c:s", "srt",
           "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=spa",
           "-shortest", str(d / "two_audio.mkv"))  # fmt: skip
    return d


@pytest.fixture
def run_pp(samples, tmp_path):
    def run(sample: str, **choices) -> tuple[dict, EnsureOutputPP, Path]:
        src = tmp_path / sample
        shutil.copy(samples / sample, src)
        spec = JobSpec(video_id=V, title="t", **choices)
        with yt_dlp.YoutubeDL({"quiet": True, "ffmpeg_location": FFMPEG}) as ydl:
            pp = EnsureOutputPP(ydl, spec)
            _, info = pp.run({"filepath": str(src), "ext": src.suffix[1:]})
        out = Path(info["filepath"])
        assert out.exists()
        assert not list(tmp_path.glob("*__conv__*"))  # temp file swapped in
        if out != src:
            assert not src.exists()  # the old file is replaced, not left behind
        return probe(out), pp, out

    return run


def test_h264_aac_mp4_is_left_alone(run_pp):
    info, pp, out = run_pp("h264_aac.mp4")
    assert not pp.last_plan.needed
    assert out.suffix == ".mp4"
    assert (codecs(info, "video"), codecs(info, "audio")) == (["h264"], ["aac"])


def test_above_1080p_rule_vp9_stays_audio_becomes_aac(run_pp):
    info, pp, out = run_pp("vp9_opus.webm")
    assert out.suffix == ".mp4" and "mp4" in info["format"]["format_name"]
    assert (codecs(info, "video"), codecs(info, "audio")) == (["vp9"], ["aac"])
    assert pp.last_plan.video_encoder is None  # video copied, not re-encoded


def test_av1_stays_in_mp4(run_pp, samples):
    if not (samples / "av1_opus.webm").exists():
        pytest.skip("no AV1 encoder in this ffmpeg")
    info, _, _ = run_pp("av1_opus.webm")
    assert (codecs(info, "video"), codecs(info, "audio")) == (["av1"], ["aac"])


def test_two_audio_tracks_subtitles_and_chapters_survive(run_pp):
    info, _, out = run_pp("two_audio.mkv")
    assert out.suffix == ".mp4"
    assert codecs(info, "audio") == ["aac", "aac"]
    langs = [s.get("tags", {}).get("language") for s in info["streams"]
             if s["codec_type"] == "audio"]  # fmt: skip
    assert langs == ["eng", "spa"]
    assert codecs(info, "subtitle") == ["mov_text"]
    assert [c["tags"]["title"] for c in info["chapters"]] == ["One", "Two"]


def test_explicit_h264_reencodes(run_pp):
    info, pp, _ = run_pp("vp9_opus.webm", codec=CodecChoice.H264)
    assert codecs(info, "video") == ["h264"]
    assert pp.last_plan.video_encoder.name == best_encoder(FFMPEG, VideoCodec.H264).name
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v["pix_fmt"] == "yuv420p"  # 8-bit 4:2:0 plays everywhere


def test_explicit_hevc_reencodes_with_apple_tag(run_pp):
    info, _, _ = run_pp("h264_aac.mp4", codec=CodecChoice.HEVC)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["codec_name"], v["codec_tag_string"]) == ("hevc", "hvc1")
    assert codecs(info, "audio") == ["aac"]


def test_webm_container_from_h264(run_pp):
    info, _, out = run_pp("h264_aac.mp4", container=Container.WEBM)
    assert out.suffix == ".webm"
    assert (codecs(info, "video"), codecs(info, "audio")) == (["vp9"], ["opus"])


def test_mkv_is_a_remux(run_pp):
    info, pp, out = run_pp("vp9_opus.webm", container=Container.MKV)
    assert out.suffix == ".mkv" and pp.last_plan.remux and not pp.last_plan.audio_converted
    assert (codecs(info, "video"), codecs(info, "audio")) == (["vp9"], ["opus"])


def test_ffmpeg_failure_keeps_the_source(run_pp, samples, tmp_path):
    src = tmp_path / "broken.webm"
    src.write_bytes(b"not a video")
    spec = JobSpec(video_id=V, title="t")
    with yt_dlp.YoutubeDL({"quiet": True, "ffmpeg_location": FFMPEG}) as ydl:
        pp = EnsureOutputPP(ydl, spec)
        streams_free = {"filepath": str(src), "ext": "webm"}
        pp.get_metadata_object = lambda path: {"streams": [{"index": 0, "codec_type": "video",
                                                            "codec_name": "vp9"}]}  # fmt: skip
        with pytest.raises(yt_dlp.utils.PostProcessingError, match="ffmpeg failed"):
            pp.run(streams_free)
    assert src.exists() and not list(tmp_path.glob("*__conv__*"))


def test_audio_only_mp3_with_ytdlp_extract_audio(samples, tmp_path):
    src = tmp_path / "a.webm"
    shutil.copy(samples / "vp9_opus.webm", src)
    settings = audio_postprocessor(
        JobSpec(video_id=V, title="t", mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3)
    )
    with yt_dlp.YoutubeDL({"quiet": True, "ffmpeg_location": FFMPEG}) as ydl:
        pp_cls = yt_dlp.postprocessor.get_postprocessor(settings.pop("key"))
        pp = pp_cls(ydl, **settings)
        _, info = pp.run({"filepath": str(src), "ext": "webm", "acodec": "opus"})
    out = Path(info["filepath"])
    assert out.suffix == ".mp3"
    assert codecs(probe(out), "audio") == ["mp3"]


ALL_ENCODERS = [(c, e) for c, encs in VIDEO_ENCODERS.items() for e in encs]


@pytest.mark.parametrize(("codec", "encoder"), ALL_ENCODERS, ids=[e.name for _, e in ALL_ENCODERS])
def test_each_encoder_setting_produces_its_codec(samples, tmp_path, codec, encoder):
    # Every encoder this PC has (NVENC/QSV/AMF only where that GPU exists), with
    # the exact options the app uses, on a file that also has audio.
    if not encoder_works(FFMPEG, encoder):
        pytest.skip(f"{encoder.name} not usable here")
    src = samples / ("vp9_opus.webm" if codec is VideoCodec.H264 else "h264_aac.mp4")
    out = tmp_path / "out.mkv"
    plan = plan_conversion(probe(src)["streams"], src.suffix, "mkv", codec, lambda c: encoder)
    assert plan.video_encoder is encoder
    ffmpeg("-i", str(src), *plan.args, str(out))
    assert codecs(probe(out), "video") == [codec.value]
