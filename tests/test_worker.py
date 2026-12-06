"""M1.8: the download worker process and its event protocol.

The end-to-end tests run real worker processes. Offline ones download from a
local HTTP server (with Range support and optional throttling) using a
pre-probed info dict, so killing and resuming is tested without YouTube. The
``network`` test does the same against a real 19-second YouTube video.
"""

import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from getthatvid.config import CollisionPolicy
from getthatvid.core.binaries import find_binaries
from getthatvid.core.filenames import MAX_PATH, build_name
from getthatvid.core.jobspec import ClipRange, DownloadMode, JobSpec
from getthatvid.core.worker import (
    EventWriter,
    Phase,
    WorkerJob,
    download_phase,
    postprocessor_phase,
    progress_fields,
)
from getthatvid.core.worker_client import JobObject, WorkerProcess, worker_command

_bins = find_binaries(probe_versions=False)
FFMPEG = str(_bins.ffmpeg.path) if _bins.ffmpeg else None
needs_ffmpeg = pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not found")
VID = "abcdefghijk"


# --- protocol pieces ----------------------------------------------------------------


def test_job_round_trip(tmp_path):
    spec = JobSpec(video_id=VID, title="T", mode=DownloadMode.AUDIO_ONLY, clip=ClipRange(1, 2))
    job = WorkerJob(
        spec,
        build_name(spec, tmp_path, max_path=MAX_PATH),
        CollisionPolicy.OVERWRITE,
        {"ffmpeg_location": "C:/ff/ffmpeg.exe", "js_runtimes": {"deno": {"path": "d"}}},
    )
    path = tmp_path / "job.json"
    job.write(path)
    assert WorkerJob.read(path) == job


def test_job_rejects_other_protocol_versions():
    with pytest.raises(ValueError, match="protocol"):
        WorkerJob.from_dict({"protocol": 99})


@pytest.mark.parametrize(
    ("info", "phase"),
    [
        ({"vcodec": "avc1.4d401e", "acodec": "none"}, Phase.DOWNLOADING_VIDEO),
        ({"vcodec": "none", "acodec": "opus"}, Phase.DOWNLOADING_AUDIO),
        ({"vcodec": "avc1", "acodec": "mp4a.40.2"}, Phase.DOWNLOADING_VIDEO),
        ({}, Phase.DOWNLOADING_VIDEO),
    ],
)
def test_download_phase(info, phase):
    assert download_phase({"info_dict": info}) is phase


def test_postprocessor_phases():
    assert postprocessor_phase("Merger") is Phase.MERGING
    assert postprocessor_phase("EnsureOutput") is Phase.CONVERTING
    assert postprocessor_phase("FFmpegExtractAudio") is Phase.CONVERTING
    assert postprocessor_phase("EmbedThumbnail") is Phase.EMBEDDING
    assert postprocessor_phase("MoveFiles") is None


def test_progress_fields():
    f = progress_fields({"downloaded_bytes": 250, "total_bytes_estimate": 1000.0, "speed": 5.0})
    assert f == {"pct": 25.0, "bytes": 250, "total": 1000, "speed": 5.0, "eta": None}
    assert progress_fields({"downloaded_bytes": 5})["pct"] is None


class _Sink:
    def __init__(self):
        self.lines = []

    def write(self, s):
        self.lines.append(s)

    def flush(self):
        pass


def test_event_writer_throttles_progress_per_phase():
    now = [0.0]
    sink = _Sink()
    w = EventWriter(sink, clock=lambda: now[0])
    w.progress(Phase.DOWNLOADING_VIDEO, pct=1)
    w.progress(Phase.DOWNLOADING_VIDEO, pct=2)  # dropped: too soon
    w.progress(Phase.DOWNLOADING_AUDIO, pct=1)  # other phase: kept
    w.progress(Phase.DOWNLOADING_VIDEO, pct=3, force=True)  # forced: kept
    now[0] = 1.0
    w.progress(Phase.DOWNLOADING_VIDEO, pct=4)
    w.emit("log", level="warning", message="ünïcode")
    events = [json.loads(line) for line in sink.lines]
    assert [e.get("pct") for e in events] == [1, 1, 3, 4, None]
    assert all(line.endswith("\n") for line in sink.lines)


def test_worker_command_in_dev():
    assert worker_command(Path("j.json"))[1:] == ["-m", "getthatvid", "--worker", "j.json"]


def test_bad_job_file_is_an_error_event(tmp_path):
    bad = tmp_path / "job.json"
    bad.write_text("{not json", encoding="utf-8")
    with WorkerProcess(bad) as w:
        events = list(w.events())
        code = w.wait(30)
    assert code == 2
    assert events[-1]["event"] == "error"
    assert "job file" in events[-1]["error"]["message"]


# --- killing the process tree --------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects")
def test_job_object_kills_children_too():
    # A parent that starts a long-sleeping child and prints the child's PID.
    script = (
        "import subprocess, sys, time;"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print(c.pid, flush=True); time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    job = JobObject()
    job.assign(proc)
    child_pid = int(proc.stdout.readline())
    job.terminate()
    proc.wait(10)
    job.close()
    assert not _pid_alive(child_pid)


def _pid_alive(pid: int) -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
    ).stdout
    return str(pid) in out


# --- offline end-to-end: a local "YouTube" -------------------------------------------


class _Media(BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}  # noqa: RUF012 - set per test
    delay = 0.0  # seconds per 16 KiB chunk (throttle)
    ranges: list[int] = []  # noqa: RUF012 - start offsets requested

    def log_message(self, *args):
        pass

    def _headers(self, data: bytes) -> tuple[int, int]:
        start, end = 0, len(data) - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a or 0)
            end = min(int(b), end) if b else end
            type(self).ranges.append(start)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        return start, end

    def do_HEAD(self):
        data = self.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        self._headers(data)

    def do_GET(self):
        data = self.files.get(self.path)
        if data is None:
            self.send_error(404)
            return
        start, end = self._headers(data)
        try:
            for i in range(start, end + 1, 16384):
                self.wfile.write(data[i : min(i + 16384, end + 1)])
                if self.delay:
                    time.sleep(self.delay)
        except (ConnectionError, OSError):
            pass  # the worker was killed mid-download


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if FFMPEG is None:
        pytest.skip("ffmpeg not found")
    d = tmp_path_factory.mktemp("media")
    run = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error"]
    subprocess.run(
        [
            *run,
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x240:r=30:d=2",
            "-an",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(d / "v.mp4"),
        ],
        check=True,
    )
    subprocess.run(
        [*run, "-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "aac", str(d / "a.m4a")], check=True
    )
    # ~2.4 MB of audio, big enough to kill mid-download when throttled.
    subprocess.run([*run, "-f", "lavfi", "-i", "anoisesrc=d=60:a=0.5", "-c:a", "aac",
                    "-b:a", "320k", str(d / "big.m4a")], check=True)  # fmt: skip
    return {name: (d / name).read_bytes() for name in ("v.mp4", "a.m4a", "big.m4a")}


@pytest.fixture
def server(media):
    _Media.files = {f"/{k}": v for k, v in media.items()}
    _Media.delay = 0.0
    _Media.ranges = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Media)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()


def _info(base: str, media: dict, *, video: bool = True, audio: str = "a.m4a") -> dict:
    formats = [
        {"format_id": "140", "url": f"{base}/{audio}", "ext": "m4a", "protocol": "http",
         "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128,
         "filesize": len(media[audio])},
    ]  # fmt: skip
    if video:
        formats.append(
            {"format_id": "134", "url": f"{base}/v.mp4", "ext": "mp4", "protocol": "http",
             "vcodec": "avc1.4d401e", "acodec": "none", "width": 320, "height": 240,
             "fps": 30, "filesize": len(media["v.mp4"])}
        )  # fmt: skip
    return {
        "_type": "video", "id": VID, "title": "Local test", "formats": formats,
        "extractor": "youtube", "extractor_key": "Youtube",
        "webpage_url": f"https://www.youtube.com/watch?v={VID}", "duration": 2,
    }  # fmt: skip


def _run(job: WorkerJob, tmp_path: Path, *, kill_when=None) -> tuple[list[dict], int]:
    path = tmp_path / "job.json"
    job.write(path)
    events = []
    with WorkerProcess(path) as w:
        for e in w.events():
            events.append(e)
            if kill_when and kill_when(e):
                w.kill()
                break
        code = w.wait(60)
    return events, code


def _job(spec: JobSpec, folder: Path, info: dict) -> WorkerJob:
    return WorkerJob(
        spec,
        build_name(spec, folder, max_path=MAX_PATH),
        ytdlp_options={"ffmpeg_location": FFMPEG},
        info=info,
    )


@needs_ffmpeg
def test_worker_events_are_ordered_and_file_is_made(server, media, tmp_path):
    out = tmp_path / "out"
    spec = JobSpec(video_id=VID, title="Local test")
    events, code = _run(_job(spec, out, _info(server, media)), tmp_path)
    assert code == 0, events
    kinds = [e["event"] for e in events]
    assert kinds[0] == "start" and kinds[-1] == "done"
    phases = [e["phase"] for e in events if e["event"] == "progress"]
    order = [p for i, p in enumerate(phases) if i == 0 or phases[i - 1] != p]
    assert order == ["downloading_video", "downloading_audio", "merging", "converting", "done"]
    files = events[-1]["files"]
    assert files == [str((out / "Local test [abcdefghijk].mp4").resolve())]
    assert Path(files[0]).stat().st_size > 0
    assert not list(out.glob("*.part")) and not list(out.glob("*.f1*"))


@needs_ffmpeg
def test_killed_download_resumes_from_part_file(server, media, tmp_path):
    out = tmp_path / "out"
    spec = JobSpec(video_id=VID, title="Big", mode=DownloadMode.AUDIO_ONLY)
    job = _job(spec, out, _info(server, media, video=False, audio="big.m4a"))

    _Media.delay = 0.05  # ~320 KB/s: about 7 s for the whole file
    events, _ = _run(job, tmp_path, kill_when=lambda e: (e.get("bytes") or 0) > 300_000)
    assert events[-1]["event"] == "progress"  # killed mid-download, no done/error
    parts = list(out.glob("*.part"))
    assert len(parts) == 1
    kept = parts[0].stat().st_size
    assert kept > 0

    _Media.delay = 0.0
    _Media.ranges.clear()
    events, code = _run(job, tmp_path)
    assert code == 0, events
    first = next(e for e in events if e["event"] == "progress" and e.get("bytes") is not None)
    assert first["bytes"] >= kept  # counted from the part file, not from 0
    assert any(start >= kept for start in _Media.ranges)  # asked the server to continue
    final = Path(events[-1]["files"][0])
    assert final.suffix == ".m4a"
    assert final.stat().st_size == len(media["big.m4a"])  # nothing duplicated or lost


@needs_ffmpeg
def test_download_error_is_reported(server, media, tmp_path):
    info = _info(server, media)
    for f in info["formats"]:
        f["url"] = f"{server}/missing"
    events, code = _run(_job(JobSpec(video_id=VID, title="x"), tmp_path / "o", info), tmp_path)
    assert code == 1
    assert events[-1]["event"] == "error"
    assert "404" in events[-1]["error"]["message"]
    assert events[-1]["error"]["title"]  # plain-language ErrorInfo (M1.10)


@needs_ffmpeg
def test_cancel_by_closing_stdin(server, media, tmp_path):
    spec = JobSpec(video_id=VID, title="Big", mode=DownloadMode.AUDIO_ONLY)
    job = _job(spec, tmp_path / "o", _info(server, media, video=False, audio="big.m4a"))
    _Media.delay = 0.05
    path = tmp_path / "job.json"
    job.write(path)
    with WorkerProcess(path) as w:
        events = []
        for e in w.events():
            events.append(e)
            if e["event"] == "progress":
                w.cancel()
        code = w.wait(30)
    assert code == 3 and events[-1]["event"] == "cancelled"


# --- the real thing ------------------------------------------------------------------


@pytest.mark.network
@needs_ffmpeg
def test_real_worker_on_short_youtube_video(tmp_path):
    spec = JobSpec(video_id="jNQXAC9IVRw", title="Me at the zoo", max_resolution=240)
    job = WorkerJob(spec, build_name(spec, tmp_path), ytdlp_options=_bins.ytdlp_options())
    events, code = _run(job, tmp_path)
    assert code == 0, events
    phases = [e["phase"] for e in events if e["event"] == "progress"]
    order = [p for i, p in enumerate(phases) if i == 0 or phases[i - 1] != p]
    assert order == [
        "probing", "downloading_video", "downloading_audio", "merging", "converting", "done",
    ]  # fmt: skip
    assert Path(events[-1]["files"][0]).name == "Me at the zoo [jNQXAC9IVRw].mp4"
