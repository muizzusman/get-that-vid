"""M4.4: live streams and premieres: waiting for the start, recording with
elapsed time instead of a percentage, and Stop keeping what was recorded."""

import io
import json
from types import SimpleNamespace

import pytest
from yt_dlp.utils import DownloadError

from getthatvid.core import worker as W
from getthatvid.core.choices import Preset, available_presets, live_line, plan, starts_in
from getthatvid.core.filenames import build_name
from getthatvid.core.jobspec import JobSpec
from getthatvid.core.models import LiveStatus, VideoInfo
from getthatvid.core.options import build_options
from getthatvid.core.worker import (
    EventWriter,
    LiveTicker,
    Phase,
    download_phase,
    extract_waiting,
    progress_fields,
    wait_seconds,
)
from getthatvid.core.worker_client import WorkerProcess
from getthatvid.services.store import JobState
from getthatvid.ui.queue_model import Action, QueueRow, actions_for, row_actions, status_text

VID = "abcdefghijk"
NOT_STARTED = f"ERROR: [youtube] {VID}: This live event will begin in 28 minutes."


def events_of(buf: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in buf.getvalue().splitlines()]


def upcoming_raw(**kw) -> dict:
    return {
        "id": VID, "title": "Soon", "live_status": "is_upcoming", "formats": [],
        "webpage_url": f"https://www.youtube.com/watch?v={VID}", **kw,
    }  # fmt: skip


def info_of(raw: dict) -> VideoInfo:
    return VideoInfo.from_info(raw, raw["webpage_url"])


# --- waiting for a stream or premiere to start ------------------------------------------


def test_wait_seconds_is_bounded_and_follows_the_start_time():
    assert wait_seconds(None, 0) == 60
    assert wait_seconds(100, 0) == 100
    assert wait_seconds(5, 0) == W.WAIT_MIN_S  # due any moment: still not hammering YouTube
    assert wait_seconds(-50, 0) == W.WAIT_MIN_S  # late start
    assert wait_seconds(86400, 0) == W.WAIT_MAX_S  # start times move: look again


class FakeYDL:
    """Says "not started" *waits* times, then returns the live stream."""

    def __init__(self, waits: int, release: float | None = 1000.0, error: str = NOT_STARTED):
        self.params: dict = {}
        self.waits, self.release, self.error = waits, release, error
        self.flag_seen: list[bool] = []

    def extract_info(self, url, download=False, process=True):
        flag = bool(self.params.get("ignore_no_formats_error"))
        self.flag_seen.append(flag)
        if flag:
            return upcoming_raw(release_timestamp=self.release)
        if self.waits > 0:
            self.waits -= 1
            raise DownloadError(self.error)
        return {"id": VID, "live_status": "is_live", "is_live": True}


def test_waits_until_the_stream_starts_then_returns_it():
    ydl, buf, sleeps = FakeYDL(waits=2), io.StringIO(), []
    info = extract_waiting(ydl, JobSpec(video_id=VID, title="t"), EventWriter(buf),
                           clock=lambda: 900.0, sleep=sleeps.append)  # fmt: skip
    assert info["live_status"] == "is_live"
    assert sleeps == [100.0, 100.0]
    waiting = [e for e in events_of(buf) if e.get("phase") == "waiting"]
    assert [e["eta"] for e in waiting] == [100, 100]  # seconds until the start
    assert "ignore_no_formats_error" not in ydl.params  # only ever switched on briefly


def test_unknown_start_time_looks_again_every_minute():
    ydl, sleeps = FakeYDL(waits=1, release=None), []
    extract_waiting(ydl, JobSpec(video_id=VID, title="t"), EventWriter(io.StringIO()),
                    clock=lambda: 0.0, sleep=sleeps.append)  # fmt: skip
    assert sleeps == [60.0]


def test_no_waiting_when_turned_off():
    with pytest.raises(DownloadError):
        extract_waiting(FakeYDL(waits=1), JobSpec(video_id=VID, title="t", wait_for_start=False),
                        EventWriter(io.StringIO()), sleep=lambda s: None)  # fmt: skip


def test_other_errors_are_never_waited_on():
    ydl, sleeps = FakeYDL(waits=1, error="ERROR: [youtube] x: Private video"), []
    with pytest.raises(DownloadError):
        extract_waiting(ydl, JobSpec(video_id=VID, title="t"), EventWriter(io.StringIO()),
                        sleep=sleeps.append)  # fmt: skip
    assert sleeps == [] and ydl.flag_seen == [False]


# --- recording -----------------------------------------------------------------------------


def test_live_progress_has_no_percentage_and_reports_elapsed_time():
    d = {"status": "downloading", "downloaded_bytes": 5000, "total_bytes_estimate": 9000,
         "elapsed": 12.34, "info_dict": {"is_live": True}}  # fmt: skip
    assert download_phase(d) is Phase.RECORDING
    assert progress_fields(d) == {"pct": None, "bytes": 5000, "total": None,
                                  "speed": None, "eta": 12.3}  # fmt: skip


def test_ticker_reports_time_and_size_until_a_later_phase(tmp_path):
    out = build_name(JobSpec(video_id=VID, title="Live"), tmp_path)
    out.stem_path.parent.mkdir(parents=True, exist_ok=True)
    out.path("mp4").with_name(out.path("mp4").name + ".part").write_bytes(b"x" * 1234)
    (tmp_path / "Other [zzzzzzzzzzz].mp4.part").write_bytes(b"y" * 99)  # someone else's
    buf, now = io.StringIO(), [100.0]
    events = EventWriter(buf)
    ticker = LiveTicker(events, out, clock=lambda: now[0])
    now[0] = 175.0
    assert ticker.tick()
    (last,) = events_of(buf)
    assert last["phase"] == "recording" and last["bytes"] == 1234 and last["eta"] == 75.0
    assert last["pct"] is None and last["total"] is None
    events.progress(Phase.MERGING, force=True, pct=None)
    assert not ticker.tick()  # recording is over: the ticker steps aside


def test_stop_interrupts_and_asks_ffmpeg_to_quit(monkeypatch):
    calls = []
    monkeypatch.setattr("_thread.interrupt_main", lambda: calls.append("interrupt"))
    running = SimpleNamespace(poll=lambda: None, stdin=io.BytesIO())
    finished = SimpleNamespace(poll=lambda: 0, stdin=io.BytesIO())
    monkeypatch.setattr(W, "_FFMPEG_PROCS", [running, finished])
    W.stop_recording()
    assert calls == ["interrupt"]
    assert running.stdin.getvalue() == b"q" and finished.stdin.getvalue() == b""


def test_ffmpeg_processes_are_tracked_once(monkeypatch):
    import yt_dlp.downloader.external as external

    monkeypatch.setattr(external, "Popen", external.Popen)  # restored afterwards
    W.track_ffmpeg()
    tracked = external.Popen
    W.track_ffmpeg()
    assert external.Popen is tracked and tracked._getthatvid_tracked


def test_worker_process_stop_keeps_stdin_open():
    w = WorkerProcess.__new__(WorkerProcess)
    w.proc = SimpleNamespace(stdin=io.BytesIO())
    w.stop()
    assert w.proc.stdin.getvalue() == b"stop\n" and not w.proc.stdin.closed


# --- looking up a stream that hasn't started ---------------------------------------------


class FakeDL:
    def __init__(self, opts, error=NOT_STARTED):
        self.opts, self.error = opts, error

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False, process=True):
        if self.opts.get("ignore_no_formats_error"):
            return upcoming_raw(release_timestamp=2_000_000_000)
        raise DownloadError(self.error)


def test_probe_shows_an_upcoming_stream(monkeypatch):
    from getthatvid.core import probe

    monkeypatch.setattr(probe, "youtube_dl", FakeDL)
    info = probe.probe_video(f"https://www.youtube.com/watch?v={VID}")
    assert info.live_status is LiveStatus.IS_UPCOMING and info.title == "Soon"


def test_probe_keeps_real_errors(monkeypatch):
    from getthatvid.core import probe

    monkeypatch.setattr(
        probe, "youtube_dl", lambda o: FakeDL(o, "ERROR: [youtube] x: Private video")
    )
    with pytest.raises(probe.ProbeError, match="Private"):
        probe.probe_video(f"https://www.youtube.com/watch?v={VID}")


# --- choices -----------------------------------------------------------------------------


def test_upcoming_allows_every_choice_and_records_from_the_start():
    info = info_of(upcoming_raw())
    options = build_options(info)
    assert options.upcoming
    assert available_presets(options) == [Preset.BEST, Preset.P1080, Preset.P720,
                                          Preset.P480, Preset.MP3, Preset.M4A]  # fmt: skip
    spec = JobSpec.for_video(info)
    assert spec.live_from_start and spec.wait_for_start
    assert spec.problems(options) == []
    assert JobSpec.for_video(info, live_from_start=False).live_from_start is False


def test_a_finished_video_without_formats_is_still_a_problem():
    info = info_of(upcoming_raw(live_status="not_live"))
    options = build_options(info)
    assert not options.upcoming
    assert len(JobSpec.for_video(info).problems(options)) == 2


@pytest.mark.parametrize(("seconds", "text"), [
    (30, "in under a minute"), (25 * 60, "in 25 min"), (2 * 3600, "in 2 h"),
    (2 * 3600 + 600, "in 2 h 10 min"), (86400, "in 1 day"), (3 * 86400, "in 3 days"),
])  # fmt: skip
def test_starts_in(seconds, text):
    assert starts_in(seconds) == text


def test_plan_says_what_happens_with_live_and_upcoming():
    live = info_of(upcoming_raw(live_status="is_live"))
    spec = JobSpec.for_video(live)
    assert live_line(spec, live) == "Live: records from now until you press Stop"
    assert "from the start" in live_line(spec.with_changes(live_from_start=True), live)
    soon = info_of(upcoming_raw(release_timestamp=1800))
    assert live_line(JobSpec.for_video(soon), soon, now=0) == (
        "Not started: waits for it (in 30 min), then records it"
    )
    assert live_line(JobSpec.for_video(soon), soon, now=5000) == (
        "Not started: waits for it, then records it"
    )
    assert plan(JobSpec.for_video(soon), soon, build_options(soon)).ok
    vod = info_of(upcoming_raw(live_status="was_live"))
    assert live_line(JobSpec.for_video(vod), vod) is None


# --- the queue -----------------------------------------------------------------------------


def row(**kw) -> QueueRow:
    return QueueRow(id=1, spec=JobSpec(video_id=VID, title="t"), state=JobState.RUNNING, **kw)


def test_queue_text_while_recording_and_waiting():
    assert status_text(row(phase="recording", eta=75, bytes=5 * 1024 * 1024)) == (
        "Recording · 1:15 · 5.0 MB"
    )
    assert status_text(row(phase="recording")) == "Recording"
    assert status_text(row(phase="waiting", eta=1500)) == (
        "Waiting for the stream to start · starts in 25:00"
    )
    assert status_text(row(phase="waiting")) == "Waiting for the stream to start"


def test_a_recording_offers_stop():
    recording = row(phase="recording")
    assert row_actions(recording.state, recording.phase) == (Action.STOP, Action.CANCEL)
    assert Action.STOP in actions_for([recording])
    assert Action.STOP not in actions_for([row(phase="downloading_video")])


def test_not_started_messages_are_logged_as_info():
    buf = io.StringIO()
    logger = W._EventLogger(EventWriter(buf))
    logger.error(NOT_STARTED)
    logger.warning("[youtube] Premieres in 3 hours")
    logger.error("ERROR: [youtube] x: Private video")
    assert [e["level"] for e in events_of(buf)] == ["info", "info", "error"]
