"""The real YouTube (M5.3). Run with ``pytest tests/integration --network``;
CI does every night (.github/workflows/nightly.yml).

The list is short and stable on purpose: the first YouTube video (19 seconds,
with subtitles by its creator) and the Blender Foundation's channel, whose
films are under a free licence. If YouTube asks for a sign-in, the test is
skipped (conftest.py).
"""

import os
import time
from pathlib import Path

import pytest

from getthatvid.core.errors import ErrorCode, classify
from getthatvid.core.filenames import build_name
from getthatvid.core.jobspec import AudioOutput, ClipRange, DownloadMode, JobSpec
from getthatvid.core.probe import ProbeError, list_playlist, probe_video
from getthatvid.core.worker import WorkerJob
from localyt import BINS, needs_ffmpeg
from test_embed import probe
from test_worker import _run

pytestmark = pytest.mark.network

FIRST_VIDEO = "jNQXAC9IVRw"  # "Me at the zoo", 19 s
FILM_4K = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"  # Big Buck Bunny
CHANNEL = "https://www.youtube.com/@BlenderOfficial/videos"
BIG_PLAYLIST = "https://www.youtube.com/playlist?list=UUSMOQeBJ2RAnuFungnQOxLg"  # its uploads


def download(tmp_path: Path, **choices) -> tuple[list[dict], list[Path]]:
    """Run a real worker on the 19-second video; returns its events and files."""
    spec = JobSpec(video_id=FIRST_VIDEO, title="Me at the zoo", **choices)
    job = WorkerJob(spec, build_name(spec, tmp_path), ytdlp_options=BINS.ytdlp_options())
    events, code = _run(job, tmp_path)
    assert code == 0, events
    return events, [Path(f) for f in events[-1]["files"]]


# --- looking up -------------------------------------------------------------------------


def test_4k_formats_are_found():
    info = probe_video(FILM_4K, base_opts=BINS.ytdlp_options())
    assert info.id == "aqz-KE-bpKQ"
    assert info.duration and info.duration > 60
    heights = {f.get("height") for f in info.raw["formats"] if f.get("height")}
    assert max(heights) >= 2160  # JS challenges solved: 4K formats present


def test_a_missing_video_is_explained():
    with pytest.raises(ProbeError) as err:
        probe_video("https://www.youtube.com/watch?v=xxxxxxxxxxx", BINS.ytdlp_options())
    assert classify(str(err.value)).code is ErrorCode.UNAVAILABLE, err.value


def test_a_channel_lists_its_videos():
    with list_playlist(CHANNEL, limit=5) as listing:
        entries = list(listing)
    assert "Blender" in listing.header.title
    assert len(entries) == 5 and all(e.id and e.title for e in entries)


@pytest.mark.slow
def test_a_500_video_playlist_lists_quickly():
    start = time.perf_counter()
    with list_playlist(BIG_PLAYLIST, limit=500) as listing:
        entries = list(listing)
    elapsed = time.perf_counter() - start
    assert len(entries) == 500
    assert len({e.id for e in entries}) == 500
    allowed = 20 if os.environ.get("CI") else 5  # CI's machines and network vary a lot
    assert elapsed < allowed, f"took {elapsed:.1f}s"


# --- downloading ------------------------------------------------------------------------


@needs_ffmpeg
def test_video_download_goes_through_every_phase(tmp_path):
    events, files = download(tmp_path, max_resolution=240)
    phases = [e["phase"] for e in events if e["event"] == "progress"]
    order = [p for i, p in enumerate(phases) if i == 0 or phases[i - 1] != p]
    assert order == [
        "probing", "downloading_video", "downloading_audio", "merging", "converting",
        "embedding", "done",
    ]  # fmt: skip
    assert [f.name for f in files] == ["Me at the zoo [jNQXAC9IVRw].mp4"]


@needs_ffmpeg
def test_audio_only_as_mp3(tmp_path):
    _, (file,) = download(tmp_path, mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3)
    found = probe(file)
    assert file.suffix == ".mp3"
    assert found["streams"][0]["codec_name"] == "mp3"
    assert float(found["format"]["duration"]) == pytest.approx(19, abs=1)


@needs_ffmpeg
def test_a_clip_with_subtitles_as_a_file(tmp_path):
    _, (video, srt) = download(tmp_path, max_resolution=240, clip=ClipRange(5, 10),
                               subtitles=("manual:en",), embed_subtitles=False)  # fmt: skip
    assert float(probe(video)["format"]["duration"]) == pytest.approx(5, abs=1)
    assert srt.name.endswith(".en.srt")
    assert "-->" in srt.read_text(encoding="utf-8")
