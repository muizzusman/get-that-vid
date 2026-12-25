"""M1.6: plays-everywhere output rules (pure parts; ffmpeg runs in test_convert.py)."""

import copy
import json
from pathlib import Path

import pytest

from getthatvid.core.jobspec import AudioOutput, CodecChoice, Container, DownloadMode, JobSpec
from getthatvid.core.options import VideoCodec
from getthatvid.core.output import (
    VIDEO_ENCODERS,
    Encoder,
    audio_postprocessor,
    describe,
    merge_format,
    pick_encoder,
    plan_conversion,
    required_video_codec,
    target_container,
)
from getthatvid.core.postprocess import ytdlp_output_options
from getthatvid.core.selector import build_selection, choose_formats

FIXTURES = Path(__file__).parents[1] / "fixtures" / "info"
V = "LXb3EKWsInQ"
NVENC = VIDEO_ENCODERS[VideoCodec.H264][0]


def spec(**kw) -> JobSpec:
    return JobSpec(video_id=V, title="t", **kw)


def video(codec="h264", i=0, **kw):
    return {"index": i, "codec_type": "video", "codec_name": codec, **kw}


def audio(codec="aac", i=1, channels=2):
    return {"index": i, "codec_type": "audio", "codec_name": codec, "channels": channels}


def never(codec):  # encoder_for that must not be called
    raise AssertionError(f"tried to pick an encoder for {codec}")


# --- targets -----------------------------------------------------------------------


def test_targets():
    assert target_container(spec()) == "mp4"  # D7/D21: MP4, even above 1080p
    assert target_container(spec(container=Container.MKV)) == "mkv"
    assert target_container(spec(mode=DownloadMode.AUDIO_ONLY)) is None
    assert required_video_codec(spec()) is None
    assert required_video_codec(spec(codec=CodecChoice.HEVC)) is VideoCodec.HEVC
    assert merge_format(spec()) == "mp4"
    assert merge_format(spec(container=Container.WEBM)) == "mkv"  # converted afterwards


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (AudioOutput.ORIGINAL, {"key": "FFmpegExtractAudio", "preferredcodec": "best"}),
        (AudioOutput.MP3, {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                           "preferredquality": "0"}),
        (AudioOutput.FLAC, {"key": "FFmpegExtractAudio", "preferredcodec": "flac"}),
    ],
)  # fmt: skip
def test_audio_postprocessor(output, expected):
    assert audio_postprocessor(spec(mode=DownloadMode.AUDIO_ONLY, audio_output=output)) == expected
    assert audio_postprocessor(spec()) is None


def test_ytdlp_output_options():
    assert ytdlp_output_options(spec()) == {"merge_output_format": "mp4", "writethumbnail": True}
    assert ytdlp_output_options(spec(mode=DownloadMode.VIDEO_ONLY, embed_thumbnail=False)) == {}
    audio_only = ytdlp_output_options(spec(mode=DownloadMode.AUDIO_ONLY))
    assert audio_only["postprocessors"][0]["key"] == "FFmpegExtractAudio"


# --- encoders ----------------------------------------------------------------------


def test_pick_encoder_prefers_first_working_hardware():
    assert pick_encoder(VideoCodec.H264, lambda e: True).name == "h264_nvenc"
    assert pick_encoder(VideoCodec.H264, lambda e: e.name == "h264_qsv").name == "h264_qsv"
    assert pick_encoder(VideoCodec.H264, lambda e: not e.hardware).name == "libx264"
    # nothing works: the software encoder, so ffmpeg reports the real error
    assert pick_encoder(VideoCodec.AV1, lambda e: False).name == "libaom-av1"


def test_every_codec_ends_in_a_software_encoder():
    for codec, encoders in VIDEO_ENCODERS.items():
        assert not encoders[-1].hardware, codec


# --- conversion plans --------------------------------------------------------------


def test_h264_aac_mp4_needs_nothing():
    plan = plan_conversion([video(), audio()], ".mp4", "mp4", None, never)
    assert not plan.needed


def test_vp9_opus_webm_to_mp4_copies_video_converts_audio():
    plan = plan_conversion([video("vp9"), audio("opus")], ".webm", "mp4", None, never)
    assert plan.needed and plan.remux
    assert plan.video_encoder is None
    assert plan.audio_converted == (1,)
    args = list(plan.args)
    assert args[:2] == ["-map", "0"] and "-c" in args and "copy" in args
    i = args.index("-c:1")
    assert args[i : i + 4] == ["-c:1", "aac", "-b:1", "192k"]
    assert "-map_chapters" in args and "+faststart" in args


def test_surround_audio_gets_more_bits():
    plan = plan_conversion([video("av1"), audio("opus", channels=6)], ".webm", "mp4", None, never)
    assert "384k" in plan.args


def test_every_audio_track_is_kept_and_converted():
    streams = [video("vp9"), audio("opus", 1), audio("opus", 2), audio("aac", 3)]
    plan = plan_conversion(streams, ".mkv", "mp4", None, never)
    assert plan.audio_converted == (1, 2)
    assert "-c:3" not in plan.args  # AAC is copied


def test_explicit_codec_reencodes_only_when_different():
    picked = []

    def enc(codec):
        picked.append(codec)
        return NVENC

    plan = plan_conversion([video("vp9"), audio()], ".mp4", "mp4", VideoCodec.H264, enc)
    assert plan.video_encoder is NVENC and picked == [VideoCodec.H264]
    args = list(plan.args)
    assert args[args.index("-c:0") + 1] == "h264_nvenc"
    assert "-cq:0" in args and "-b:0" in args and "-cq" not in args  # scoped to the video
    same = plan_conversion([video("h264"), audio()], ".mp4", "mp4", VideoCodec.H264, never)
    assert not same.needed


def test_hevc_in_mp4_gets_apple_tag():
    hevc = Encoder("libx265")
    plan = plan_conversion([video("h264")], ".mp4", "mp4", VideoCodec.HEVC, lambda c: hevc)
    args = list(plan.args)
    assert args[args.index("-tag:0") + 1] == "hvc1"


def test_webm_target_forces_vp9_for_h264_and_opus_for_aac():
    vp9 = Encoder("libvpx-vp9")
    plan = plan_conversion([video("h264"), audio("aac")], ".mp4", "webm", None, lambda c: vp9)
    assert plan.video_encoder is vp9
    args = list(plan.args)
    assert args[args.index("-c:1") + 1] == "libopus"
    assert "+faststart" not in args


def test_mkv_takes_anything_by_remux():
    plan = plan_conversion([video("vp9"), audio("opus")], ".webm", "mkv", None, never)
    assert plan.remux and not plan.audio_converted and plan.video_encoder is None


def test_subtitles_cover_art_and_attachments():
    streams = [
        video("h264"),
        audio("aac"),
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"},
        {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"},
        {"index": 4, "codec_type": "attachment", "codec_name": "ttf"},
        video("mjpeg", 5, disposition={"attached_pic": 1}),
    ]
    plan = plan_conversion(streams, ".mkv", "mp4", None, never)
    args = list(plan.args)
    assert plan.dropped == (3, 4)  # bitmap subs and fonts can't go in MP4
    assert args[args.index("-0:3") - 1 : args.index("-0:3") + 1] == ["-map", "-0:3"]
    assert args[args.index("-c:2") + 1] == "mov_text"
    assert "-c:3" not in args  # the cover is output stream 3 and is copied
    mkv = plan_conversion(streams, ".mkv", "mkv", None, never)
    assert not mkv.needed


def test_data_streams_do_not_shift_output_indexes():
    streams = [video("vp9"), {"index": 1, "codec_type": "data"}, audio("opus", 2)]
    plan = plan_conversion(streams, ".webm", "mp4", None, never)
    assert "-c:1" in plan.args and "-c:2" not in plan.args


# --- the summary line --------------------------------------------------------------


def _fixture(name):
    info = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    for f in info["formats"]:
        f["url"] = f"https://example.invalid/{f['format_id']}"
    info.update(_type="video", extractor="youtube", extractor_key="Youtube")
    return info


@pytest.fixture(scope="module")
def hdr():
    return _fixture("hdr_4k60")


@pytest.fixture(scope="module")
def multi():
    return _fixture("multi_audio")


def _line(info, encoder=None, **kw):
    s = JobSpec(video_id=info["id"], title="t", **kw)
    return describe(s, choose_formats(copy.deepcopy(info), build_selection(s)), encoder)


def test_describe_lines(hdr, multi):
    assert _line(hdr, max_resolution=1080) == "1080p · H.264 · MP4 · no re-encode"
    assert _line(hdr) == "2160p · VP9 · MP4 · no re-encode"
    assert _line(hdr, prefer_hdr=True) == "2160p · VP9 · HDR10 · MP4 · no re-encode"
    assert _line(hdr, codec=CodecChoice.VP9, max_resolution=1080) == (
        "1080p · VP9 · MP4 · audio → AAC"
    )
    assert _line(hdr, codec=CodecChoice.HEVC, max_resolution=1080, encoder=NVENC) == (
        "1080p · VP9 → HEVC · MP4 · re-encode on NVIDIA GPU (slow)"
    )
    assert _line(hdr, codec=CodecChoice.HEVC, encoder=Encoder("libx265")) == (
        "2160p · VP9 → HEVC · MP4 · re-encode (slow)"
    )
    assert _line(hdr, container=Container.WEBM, max_resolution=1080) == (
        "1080p · VP9 · WEBM · no re-encode"
    )
    assert _line(hdr, container=Container.MKV, max_resolution=720) == (
        "720p · H.264 · MKV · no re-encode"
    )
    assert _line(multi, mode=DownloadMode.AUDIO_ONLY) == "Audio · Opus 120 kbps · no re-encode"
    assert _line(multi, mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3) == (
        "Audio · Opus 120 kbps → MP3"
    )
    assert _line(multi, mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.M4A) == (
        "Audio · AAC 129 kbps · no re-encode"
    )
