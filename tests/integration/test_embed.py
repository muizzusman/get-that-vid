"""M4.1: thumbnail as cover art, title/channel/date tags and chapters.

The rules (what each file type can hold, the postprocessor order) are plain
unit tests. The end-to-end tests run the worker in-process against the local
"YouTube" in localyt.py, which serves a WebP thumbnail like YouTube does, and
check the finished file with ffprobe.
"""

import io
import json
import subprocess
from pathlib import Path

import pytest

from getthatvid.core.filenames import MAX_PATH, build_name
from getthatvid.core.jobspec import AudioOutput, Container, DownloadMode, JobSpec
from getthatvid.core.output import can_embed_thumbnail, embed_plan
from getthatvid.core.postprocess import postprocessors, ytdlp_output_options
from getthatvid.core.worker import EventWriter, WorkerJob, run_job
from localyt import BINS, FFMPEG, VID, Media, make_info, needs_ffmpeg

FFPROBE = str(BINS.ffprobe.path) if BINS.ffprobe else None
CHAPTERS = [
    {"start_time": 0.0, "end_time": 1.0, "title": "Intro"},
    {"start_time": 1.0, "end_time": 2.0, "title": "Main part"},
]


def spec(**choices) -> JobSpec:
    return JobSpec(video_id=VID, title="Local test", **choices)


# --- rules --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("choices", "expected"),
    [
        ({}, True),  # MP4
        ({"container": Container.MKV}, True),
        ({"container": Container.WEBM}, False),  # WebM can't hold an attachment
        ({"mode": DownloadMode.VIDEO_ONLY}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.MP3}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.M4A}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.OPUS}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.FLAC}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.ORIGINAL}, True),
        ({"mode": DownloadMode.AUDIO_ONLY, "audio_output": AudioOutput.WAV}, False),
    ],
)
def test_which_files_can_have_a_cover(choices, expected):
    assert can_embed_thumbnail(spec(**choices)) is expected


def test_embed_plan_follows_the_choices():
    plan = embed_plan(spec())
    assert plan.thumbnail and plan.metadata and plan.chapters and plan.tags
    plan = embed_plan(spec(embed_thumbnail=False, embed_metadata=False, embed_chapters=False))
    assert not (plan.thumbnail or plan.metadata or plan.chapters or plan.tags)
    assert embed_plan(spec(embed_metadata=False)).tags  # chapters still need FFmpegMetadata
    assert not embed_plan(spec(container=Container.WEBM)).thumbnail


def _order(s: JobSpec) -> list[tuple[str, str]]:
    return [(pp.pp_key(), when) for pp, when in postprocessors(s, None)]


def test_postprocessor_order_for_video():
    assert _order(spec()) == [
        ("CoverToJpg", "before_dl"),
        ("EnsureOutput", "post_process"),  # may change the container, so it comes first
        ("FileTags", "post_process"),
        ("CoverArt", "post_process"),
    ]


def test_postprocessor_order_for_audio_and_with_extras_off():
    audio = spec(mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3)
    # FFmpegExtractAudio comes from the options and runs before all of these.
    assert _order(audio) == [
        ("CoverToJpg", "before_dl"),
        ("FileTags", "post_process"),
        ("CoverArt", "post_process"),
    ]
    off = spec(embed_thumbnail=False, embed_metadata=False, embed_chapters=False)
    assert _order(off) == [("EnsureOutput", "post_process")]
    assert _order(spec(container=Container.WEBM)) == [
        ("EnsureOutput", "post_process"),
        ("FileTags", "post_process"),
    ]


def test_thumbnail_is_only_fetched_when_it_will_be_embedded():
    assert ytdlp_output_options(spec())["writethumbnail"] is True
    assert "writethumbnail" not in ytdlp_output_options(spec(embed_thumbnail=False))
    assert "writethumbnail" not in ytdlp_output_options(spec(container=Container.WEBM))


# --- end to end ---------------------------------------------------------------------


def probe(path: Path) -> dict:
    assert FFPROBE is not None
    out = subprocess.run(
        [FFPROBE, "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
         "-show_chapters", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout  # fmt: skip
    return json.loads(out)


def has_cover(info: dict) -> bool:
    for s in info["streams"]:
        if (s.get("disposition") or {}).get("attached_pic"):
            return True
        if s.get("codec_type") == "attachment" and "image" in (s.get("tags") or {}).get(
            "mimetype", ""
        ):
            return True
    return False


def tags(info: dict) -> dict[str, str]:
    return {k.lower(): v for k, v in (info["format"].get("tags") or {}).items()}


def run(s: JobSpec, folder: Path, info: dict) -> tuple[list[dict], int]:
    job = WorkerJob(
        s, build_name(s, folder, max_path=MAX_PATH), ytdlp_options={"ffmpeg_location": FFMPEG},
        info=info,
    )  # fmt: skip
    buf = io.StringIO()
    code = run_job(job, EventWriter(buf))
    return [json.loads(line) for line in buf.getvalue().splitlines()], code


def leftovers(folder: Path) -> list[str]:
    exts = {".jpg", ".webp", ".png", ".meta", ".part"}
    return [p.name for p in folder.iterdir() if p.suffix in exts or ".temp." in p.name]


pytestmark = pytest.mark.skipif(FFPROBE is None, reason="ffprobe not found")


@needs_ffmpeg
@pytest.mark.parametrize("container", [Container.AUTO, Container.MKV])
def test_video_gets_cover_tags_and_chapters(server, media, tmp_path, container):
    events, code = run(
        spec(container=container), tmp_path, make_info(server, media, thumbnail=True,
                                                       chapters=CHAPTERS),
    )  # fmt: skip
    assert code == 0, events
    out = Path(events[-1]["files"][0])
    info = probe(out)
    assert has_cover(info)
    t = tags(info)
    assert t["title"] == "Local test"
    assert t.get("artist") == "Local channel"
    assert "2026" in t.get("date", "")
    assert [c["tags"]["title"] for c in info["chapters"]] == ["Intro", "Main part"]
    assert [s["codec_type"] for s in info["streams"]].count("audio") == 1
    assert leftovers(tmp_path) == []  # the thumbnail and temp files are gone
    phases = [e["phase"] for e in events if e["event"] == "progress"]
    assert "embedding" in phases and phases.index("embedding") > phases.index("converting")


@needs_ffmpeg
def test_mp3_gets_a_cover(server, media, tmp_path):
    s = spec(mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3)
    events, code = run(s, tmp_path, make_info(server, media, video=False, thumbnail=True))
    assert code == 0, events
    info = probe(Path(events[-1]["files"][0]))
    assert has_cover(info)
    assert tags(info)["title"] == "Local test"
    assert leftovers(tmp_path) == []


@needs_ffmpeg
def test_extras_off_adds_nothing(server, media, tmp_path):
    s = spec(embed_thumbnail=False, embed_metadata=False, embed_chapters=False)
    events, code = run(s, tmp_path, make_info(server, media, thumbnail=True, chapters=CHAPTERS))
    assert code == 0, events
    info = probe(Path(events[-1]["files"][0]))
    assert not has_cover(info)
    assert info["chapters"] == []
    assert tags(info).get("title") != "Local test"
    assert "embedding" not in [e.get("phase") for e in events]
    assert leftovers(tmp_path) == []


@needs_ffmpeg
def test_webm_skips_the_cover_but_keeps_chapters(server, media, tmp_path):
    s = spec(container=Container.WEBM)
    events, code = run(s, tmp_path, make_info(server, media, thumbnail=True, chapters=CHAPTERS))
    assert code == 0, events
    out = Path(events[-1]["files"][0])
    assert out.suffix == ".webm"
    info = probe(out)
    assert not has_cover(info)
    assert len(info["chapters"]) == 2
    assert leftovers(tmp_path) == []


@needs_ffmpeg
def test_broken_thumbnail_is_a_warning_not_a_failure(server, media, tmp_path):
    Media.files["/thumb.webp"] = b"this is not an image"
    events, code = run(spec(), tmp_path, make_info(server, media, thumbnail=True))
    assert code == 0, events
    assert events[-1]["event"] == "done"
    warnings = [e["message"] for e in events if e["event"] == "log"]
    assert any("skipped" in w for w in warnings), warnings
    assert not has_cover(probe(Path(events[-1]["files"][0])))
    assert leftovers(tmp_path) == []
