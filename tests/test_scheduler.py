"""M2.2: the scheduler's state machine (with a fake worker) and an integration
run with real worker processes against the local media server."""

import itertools
import queue
import random
import threading
import time
from pathlib import Path

import pytest

from getthatvid.config import CollisionPolicy, Settings
from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.core.jobspec import DownloadMode, JobSpec
from getthatvid.core.worker import WorkerJob
from getthatvid.core.worker_client import WorkerProcess
from getthatvid.services.scheduler import (
    TRANSITIONS,
    InvalidTransition,
    Scheduler,
    backoff_delay,
    partial_files,
)
from getthatvid.services.store import JobState, Store
from localyt import FFMPEG, Media, make_info, needs_ffmpeg

Q, R, P, D, F, C = (
    JobState.QUEUED, JobState.RUNNING, JobState.PAUSED,
    JobState.DONE, JobState.FAILED, JobState.CANCELLED,
)  # fmt: skip


# These tests compare the file with the served bytes, and tags would rewrite it.
_NO_TAGS = {"embed_metadata": False, "embed_chapters": False}


def spec(n: int = 0, **kw) -> JobSpec:
    return JobSpec(video_id=f"vid{n:08d}", title=f"Video {n}", **kw)


def wait_for(cond, timeout: float = 5.0, what: str = "condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := cond():
            return result
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


# --- a scripted fake worker --------------------------------------------------------


class FakeWorker:
    def __init__(self, job_path: Path):
        self.job = WorkerJob.read(job_path)
        self.started = time.monotonic()
        self.killed = False
        self.code: int | None = None
        self.stderr_tail = ["fake stderr"]
        self._events: queue.Queue = queue.Queue()

    # the WorkerHandle side
    def events(self):
        while (event := self._events.get()) is not None:
            yield event

    stopped = False

    def stop(self):
        self.stopped = True

    def kill(self):
        self.killed = True
        if self.code is None:
            self.code = 1
        self._events.put(None)

    def wait(self, timeout=None):
        return self.code

    # the test side
    def send(self, event: str, **fields):
        self._events.put({"event": event, **fields})

    def end(self, code: int):
        self.code = code
        self._events.put(None)

    def succeed(self, *files: str):
        self.send("done", files=list(files) or [str(self.job.output.path("mp4"))])
        self.end(0)

    def fail(self, code: ErrorCode):
        self.send("error", error=ErrorInfo.from_dict({"code": code}).to_dict())
        self.end(1)


class Fakes:
    """start_worker factory that records each fake worker per job id."""

    def __init__(self):
        self.workers: dict[int, list[FakeWorker]] = {}
        self.order: list[int] = []
        self.fail_next = False
        self._lock = threading.Lock()

    def __call__(self, job_path: Path) -> FakeWorker:
        if self.fail_next:
            self.fail_next = False
            raise OSError("can't start")
        jid = int(job_path.stem.split("-")[1])
        w = FakeWorker(job_path)
        with self._lock:
            self.workers.setdefault(jid, []).append(w)
            self.order.append(jid)
        return w

    def worker(self, jid: int, n: int = 1) -> FakeWorker:
        """The n-th worker started for job *jid* (waits for it)."""
        return wait_for(
            lambda: len(self.workers.get(jid, [])) >= n and self.workers[jid][n - 1],
            what=f"worker {n} of job {jid}",
        )


class Recorder:
    def __init__(self):
        self.calls: list[tuple[int, str, dict]] = []

    def __call__(self, jid, kind, data):
        self.calls.append((jid, kind, data))

    def states(self, jid: int) -> list[JobState]:
        return [d["state"] for j, k, d in self.calls if j == jid and k == "state"]


@pytest.fixture
def env(tmp_path):
    settings = Settings(
        download_folder=str(tmp_path / "dl"),
        parallel_downloads=2,
        playlist_delay_min_s=0.0,
        playlist_delay_max_s=0.0,
    )
    store = Store(tmp_path / "db.sqlite")
    fakes = Fakes()
    rec = Recorder()
    made: list[Scheduler] = []

    def make(**kw) -> Scheduler:
        kw.setdefault("backoff", lambda err, attempt, rng: 0.01)
        s = Scheduler(
            store,
            tmp_path / "runtime",
            settings=lambda: settings,
            start_worker=fakes,
            listener=rec,
            rng=random.Random(1),
            **kw,
        )
        made.append(s)
        return s

    class Env:
        pass

    e = Env()
    e.settings, e.store, e.fakes, e.rec, e.make, e.tmp = settings, store, fakes, rec, make, tmp_path
    yield e
    for s in made:
        s.shutdown(timeout=5)
    store.close()


def state(env, jid) -> JobState:
    return env.store.get_job(jid).state


def wait_state(env, jid, want: JobState, timeout=5.0):
    wait_for(lambda: state(env, jid) is want, timeout, f"job {jid} to be {want}")


# --- every transition in the table, one scenario each ------------------------------


def _running(env):
    s = env.make()
    s.start()
    (jid,) = s.add([spec()])
    wait_state(env, jid, R)
    return s, jid, env.fakes.worker(jid)


def _failed(env):
    s, jid, w = _running(env)
    w.fail(ErrorCode.PRIVATE)
    wait_state(env, jid, F)
    return s, jid


def _cancelled(env):
    s = env.make()
    (jid,) = s.add([spec()])
    s.cancel(jid)
    return s, jid


def q_r(env):
    _running(env)


def q_p(env):
    s = env.make()  # not started: nothing runs
    (jid,) = s.add([spec()])
    s.pause(jid)
    assert state(env, jid) is P


def q_c(env):
    _cancelled(env)


def q_d(env):
    env.settings.collision_policy = CollisionPolicy.SKIP
    existing = env.tmp / "dl" / "Video 0 [vid00000000].mp4"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    s = env.make()
    s.start()
    (jid,) = s.add([spec()])
    wait_state(env, jid, D)
    job = env.store.get_job(jid)
    assert job.phase == "skipped" and job.files == (str(existing),)
    assert env.fakes.workers == {}


def q_f(env):
    env.fakes.fail_next = True
    s = env.make()
    s.start()
    (jid,) = s.add([spec()])
    wait_state(env, jid, F)
    assert "can't start" in env.store.get_job(jid).error.message


def r_d(env):
    _, jid, w = _running(env)
    w.send("progress", phase="downloading_video", pct=50.0, bytes=5, total=10, speed=1.0, eta=5)
    w.succeed("C:/out/x.mp4")
    wait_state(env, jid, D)
    job = env.store.get_job(jid)
    assert job.files == ("C:/out/x.mp4",) and job.progress == 100.0 and job.finished_at
    (entry,) = env.store.history()
    assert (entry.job_id, entry.files, entry.size) == (jid, ("C:/out/x.mp4",), None)
    assert any(k == "history" and d["entry_id"] == entry.id for _, k, d in env.rec.calls)


def r_f(env):
    _, jid = _failed(env)
    job = env.store.get_job(jid)
    assert job.error.code is ErrorCode.PRIVATE and job.attempts == 0


def r_p(env):
    s, jid, w = _running(env)
    s.pause(jid)
    wait_state(env, jid, P)
    assert w.killed


def r_c(env):
    s, jid, w = _running(env)
    s.cancel(jid)
    wait_state(env, jid, C)
    assert w.killed


def r_q(env):
    s = env.make(backoff=lambda err, attempt, rng: 3600)  # stays waiting
    s.start()
    (jid,) = s.add([spec()])
    env.fakes.worker(jid).fail(ErrorCode.NETWORK)
    wait_for(lambda: env.store.get_job(jid).attempts == 1, what="retry scheduled")
    job = env.store.get_job(jid)
    assert job.state is Q and job.phase == "retrying" and job.error.code is ErrorCode.NETWORK
    time.sleep(0.1)
    assert len(env.fakes.workers[jid]) == 1  # still backing off


def p_q(env):
    s = env.make()
    (jid,) = s.add([spec()])
    s.pause(jid)
    s.resume(jid)
    assert state(env, jid) is Q


def p_c(env):
    s = env.make()
    (jid,) = s.add([spec()])
    s.pause(jid)
    s.cancel(jid)
    assert state(env, jid) is C


def f_q(env):
    s, jid = _failed(env)
    s.retry(jid)
    env.fakes.worker(jid, 2)  # runs again
    assert env.store.get_job(jid).error is None


def f_c(env):
    s, jid = _failed(env)
    s.cancel(jid)
    assert state(env, jid) is C


def c_q(env):
    s, jid = _cancelled(env)
    s.retry(jid)
    assert state(env, jid) is Q


SCENARIOS = {
    (Q, R): q_r, (Q, P): q_p, (Q, C): q_c, (Q, D): q_d, (Q, F): q_f,
    (R, D): r_d, (R, F): r_f, (R, P): r_p, (R, C): r_c, (R, Q): r_q,
    (P, Q): p_q, (P, C): p_c,
    (F, Q): f_q, (F, C): f_c,
    (C, Q): c_q,
}  # fmt: skip


def test_scenarios_cover_every_transition():
    edges = {(a, b) for a, targets in TRANSITIONS.items() for b in targets}
    assert set(SCENARIOS) == edges


@pytest.mark.parametrize("edge", list(SCENARIOS), ids=[f"{a}->{b}" for a, b in SCENARIOS])
def test_transition(env, edge):
    SCENARIOS[edge](env)
    a, b = edge
    pairs = set()
    for jid in {j for j, _, _ in env.rec.calls}:
        states = env.rec.states(jid)
        pairs |= set(itertools.pairwise(states))
    assert (a, b) in pairs, env.rec.calls


# --- actions that aren't allowed ---------------------------------------------------

ALLOWED = {
    "pause": {Q},
    "resume": {P},
    "retry": {F, C},
    "cancel": {Q, P, F},
}


@pytest.mark.parametrize("action", list(ALLOWED))
@pytest.mark.parametrize("current", [Q, P, D, F, C])
def test_action_matrix(env, action, current):
    s = env.make()  # not started, so nothing runs
    (jid,) = s.add([spec()])
    env.store.set_state(jid, current)
    if current in ALLOWED[action]:
        getattr(s, action)(jid)
    else:
        with pytest.raises(InvalidTransition):
            getattr(s, action)(jid)
        assert state(env, jid) is current


def test_running_job_cant_be_resumed_or_retried(env):
    s, jid, _ = _running(env)
    for action in (s.resume, s.retry):
        with pytest.raises(InvalidTransition, match="running"):
            action(jid)


def test_unknown_job(env):
    with pytest.raises(KeyError):
        env.make().pause(12345)


# --- slots, order, delays ------------------------------------------------------------


def test_parallel_slots_follow_settings(env):
    s = env.make()
    s.start()
    a, _, c = s.add([spec(i) for i in range(3)])
    wait_for(lambda: len(s.running) == 2, what="two running")
    time.sleep(0.1)
    assert state(env, c) is Q
    env.settings.parallel_downloads = 3
    s.settings_changed()  # settings are read on every pass; this starts one
    env.fakes.worker(c)
    env.fakes.worker(a).succeed()
    wait_state(env, a, D)


def test_queue_order_is_priority(env):
    env.settings.parallel_downloads = 1
    s = env.make()
    a, b, c = s.add([spec(i) for i in range(3)])
    s.move(c, before=a)
    s.start()
    env.fakes.worker(c).succeed()
    env.fakes.worker(a).succeed()
    env.fakes.worker(b).succeed()
    assert env.fakes.order == [c, a, b]


def test_playlist_jobs_are_spaced_but_single_videos_are_not(env):
    env.settings.parallel_downloads = 5
    env.settings.playlist_delay_min_s = env.settings.playlist_delay_max_s = 0.4
    s = env.make()
    pl = s.add([spec(i, playlist_id="PL1") for i in range(3)])
    (single,) = s.add([spec(9)])
    t0 = time.monotonic()
    s.start()
    starts = [env.fakes.worker(j).started - t0 for j in pl]
    single_start = env.fakes.worker(single).started - t0
    assert single_start < 0.3  # not held up by the waiting playlist jobs
    assert starts[1] - starts[0] >= 0.39 and starts[2] - starts[1] >= 0.39


def test_playlist_delay_can_be_turned_off(env):
    env.settings.parallel_downloads = 3
    env.settings.playlist_delay_enabled = False
    env.settings.playlist_delay_min_s = env.settings.playlist_delay_max_s = 30
    s = env.make()
    s.start()
    ids = s.add([spec(i, playlist_id="PL1") for i in range(3)])
    for j in ids:
        env.fakes.worker(j)


def test_parallel_jobs_never_share_an_output_name(env):
    s = env.make()
    s.start()
    a, b = s.add([spec(1), spec(1)])  # the same video twice
    names = {env.fakes.worker(j).job.output.relative[-1] for j in (a, b)}
    assert names == {"Video 1 [vid00000001]", "Video 1 [vid00000001] (2)"}


# --- retries -------------------------------------------------------------------------


def test_network_errors_retry_with_backoff_then_fail(env):
    calls = []

    def backoff(err, attempt, rng):
        calls.append((err.code, attempt))
        return 0.01

    s = env.make(backoff=backoff, max_auto_retries=2)
    s.start()
    (jid,) = s.add([spec()])
    for n in (1, 2, 3):
        env.fakes.worker(jid, n).fail(ErrorCode.NETWORK)
    wait_state(env, jid, F)
    assert calls == [(ErrorCode.NETWORK, 1), (ErrorCode.NETWORK, 2)]
    assert env.store.get_job(jid).attempts == 2
    s.retry(jid)  # a manual retry starts counting again
    env.fakes.worker(jid, 4).succeed()
    wait_state(env, jid, D)
    assert env.store.get_job(jid).attempts == 0


def test_retry_after_network_error_resumes_same_output(env):
    s = env.make()
    s.start()
    (jid,) = s.add([spec()])
    first = env.fakes.worker(jid)
    first.fail(ErrorCode.NETWORK)
    assert env.fakes.worker(jid, 2).job.output == first.job.output


def test_backoff_delay_grows_and_is_capped():
    rng = random.Random(0)
    net = ErrorInfo.from_dict({"code": "NETWORK"})
    limited = ErrorInfo.from_dict({"code": "RATE_LIMITED"})
    d = [backoff_delay(net, n, rng) for n in (1, 2, 3, 10)]
    assert 4 <= d[0] <= 6 and 8 <= d[1] <= 12 and 16 <= d[2] <= 24 and d[3] <= 144
    assert 48 <= backoff_delay(limited, 1, rng) <= 72
    assert backoff_delay(limited, 20, rng) <= 900 * 1.2


def test_worker_that_dies_silently_fails_with_its_stderr(env):
    s = env.make()
    s.start()
    (jid,) = s.add([spec()])
    env.fakes.worker(jid).end(3221225477)  # access violation, no error event
    wait_state(env, jid, F)
    err = env.store.get_job(jid).error
    assert err.code is ErrorCode.UNKNOWN and not err.retryable and "fake stderr" in err.detail


# --- pause, resume, cancel details ---------------------------------------------------


def test_pause_keeps_name_and_resume_reuses_it(env):
    s, jid, w = _running(env)
    s.pause(jid)
    wait_state(env, jid, P)
    s.resume(jid)
    assert env.fakes.worker(jid, 2).job.output == w.job.output


def test_cancel_then_retry_picks_a_fresh_name(env):
    s, jid, w = _running(env)
    s.cancel(jid)
    wait_state(env, jid, C)
    assert env.store.get_job(jid).output is not None
    s.retry(jid)
    env.fakes.worker(jid, 2)
    assert env.store.get_job(jid).output == w.job.output  # rebuilt; nothing else took it


def _recording(env):
    s, jid, w = _running(env)
    w.send("progress", phase="recording", pct=None, bytes=100, total=None, speed=None, eta=3.0)
    wait_for(lambda: s._runs[jid].phase == "recording", what="recording phase")
    return s, jid, w


def test_stop_recording_keeps_it_and_finishes_as_done(env):
    s, jid, w = _recording(env)
    assert s.stop_recording(jid)
    assert w.stopped and not w.killed and state(env, jid) is R
    w.succeed()
    wait_state(env, jid, D)


def test_stop_does_nothing_unless_recording(env):
    s, jid, w = _running(env)
    assert not s.stop_recording(jid)
    assert not w.stopped
    assert not s.stop_recording(12345)


def test_pausing_a_recording_stops_it_instead(env):
    # A live stream can't be picked up where it left off, so keep what's there.
    s, jid, w = _recording(env)
    s.pause(jid)
    assert w.stopped and not w.killed
    w.succeed()
    wait_state(env, jid, D)


def test_done_wins_over_a_late_pause(env):
    s, jid, w = _running(env)
    w.send("done", files=["C:/x.mp4"])
    s.pause(jid)  # the kill arrives after the file was finished
    wait_state(env, jid, D)


def test_cancel_upgrades_a_pending_pause(env):
    s, jid, _ = _running(env)
    with s._cond:  # hold the run open so both requests land before it ends
        s.pause(jid)
        s.cancel(jid)
    wait_state(env, jid, C)


def test_cancel_running_with_delete_removes_partial_files(env):
    s, jid, w = _running(env)
    stem = w.job.output.stem_path
    stem.parent.mkdir(parents=True, exist_ok=True)
    part = stem.with_name(stem.name + ".f137.mp4.part")
    part.write_bytes(b"x")
    s.cancel(jid, delete_files=True)
    wait_state(env, jid, C)
    wait_for(lambda: not part.exists(), what="partial file deleted")


def test_cancel_paused_with_delete_removes_partial_files(env):
    s, jid, w = _running(env)
    s.pause(jid)
    wait_state(env, jid, P)
    stem = w.job.output.stem_path
    stem.parent.mkdir(parents=True, exist_ok=True)
    part = stem.with_name(stem.name + ".m4a.part")
    part.write_bytes(b"x")
    s.cancel(jid, delete_files=True)
    assert not part.exists()


def test_partial_files_never_include_the_final_or_other_files(tmp_path):
    from getthatvid.core.filenames import OutputName

    out = OutputName(tmp_path, ("A [id]",), "mp4")
    partial = [
        "A [id].f137.mp4", "A [id].f137.mp4.part", "A [id].f251.webm.part-Frag3",
        "A [id].mp4.part", "A [id].part", "A [id].mp4.ytdl", "A [id].temp.mp4",
        "A [id].__conv__.mp4", "A [id].webp", "A [id].en.vtt",
    ]  # fmt: skip
    keep = ["A [id].mp4", "A [id] (2).mp4.part", "B [id].mp4.part", "A [id].mp4.txt"]
    for name in partial + keep:
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in partial_files(out)] == sorted(partial)


def test_remove_cancels_running_jobs_first(env):
    s, jid, w = _running(env)
    s.remove([jid])
    assert w.killed and env.store.get_job(jid) is None


def test_clear_finished_includes_failed_and_cancelled(env):
    s = env.make()
    ids = s.add([spec(i) for i in range(4)])
    for jid, st in zip(ids, (D, F, C, Q), strict=True):
        env.store.set_state(jid, st)
    assert s.clear_finished() == 3
    assert [j.id for j in env.store.jobs()] == [ids[3]]


def test_pause_all_and_resume_all(env):
    s = env.make()
    s.start()
    ids = s.add([spec(i) for i in range(3)])
    wait_for(lambda: len(s.running) == 2, what="two running")
    s.pause_all()
    for jid in ids:
        wait_state(env, jid, P)
    time.sleep(0.1)
    assert not s.running
    s.resume_all()
    wait_for(lambda: len(s.running) == 2, what="running again")


def test_startup_resets_running_jobs_to_paused_and_waits_for_resume(env):
    (jid,) = env.store.add_jobs([spec()])
    env.store.set_state(jid, R)  # "the app crashed mid-download"
    s = env.make()
    assert s.start() == [jid]
    assert state(env, jid) is P
    time.sleep(0.1)
    assert env.fakes.workers == {}
    s.resume(jid)
    env.fakes.worker(jid)


def test_shutdown_saves_running_jobs_as_paused(env):
    s, jid, w = _running(env)
    s.shutdown()
    assert w.killed and state(env, jid) is P


def test_progress_reaches_store_and_listener(env):
    _, jid, w = _running(env)
    w.send("progress", phase="downloading_audio", pct=12.5, bytes=1, total=8, speed=2.0, eta=3)
    w.send("log", level="warning", message="hmm")
    wait_for(lambda: any(k == "log" for _, k, _ in env.rec.calls), what="log event")
    env.store.flush()
    job = env.store.get_job(jid)
    assert (job.phase, job.progress, job.total_bytes, job.eta) == ("downloading_audio", 12.5, 8, 3)


def test_a_broken_listener_doesnt_stop_downloads(env):
    def bad(*args):
        raise RuntimeError("listener bug")

    s = Scheduler(env.store, env.tmp / "rt", settings=lambda: env.settings,
                  start_worker=env.fakes, listener=bad)  # fmt: skip
    s.start()
    try:
        (jid,) = s.add([spec()])
        env.fakes.worker(jid).succeed()
        wait_state(env, jid, D)
    finally:
        s.shutdown()


# --- integration: real workers ---------------------------------------------------------


@needs_ffmpeg
def test_three_real_downloads_with_pause_resume_and_cancel(server, media, tmp_path):
    """3 parallel worker processes against the local server: pause and resume
    one (it continues from its .part file), cancel one (partials deleted), and
    let one finish."""
    settings = Settings(download_folder=str(tmp_path / "dl"), parallel_downloads=3)
    store = Store(tmp_path / "db.sqlite")
    infos: dict[str, dict] = {}

    def start_worker(job_path: Path) -> WorkerProcess:
        job = WorkerJob.read(job_path)  # add the pre-probed info: no YouTube needed
        WorkerJob(job.spec, job.output, job.policy, job.ytdlp_options,
                  infos[job.spec.video_id]).write(job_path)  # fmt: skip
        return WorkerProcess(job_path)

    specs = []
    for i in range(3):
        vid = f"localvid{i:03d}"
        infos[vid] = make_info(server, media, video=False, audio="big.m4a", video_id=vid,
                               title=f"Song {i}")  # fmt: skip
        specs.append(
            JobSpec(video_id=vid, title=f"Song {i}", mode=DownloadMode.AUDIO_ONLY, **_NO_TAGS)
        )

    Media.delay = 0.02  # ~800 KB/s each: about 3 s per file
    s = Scheduler(store, tmp_path / "runtime", settings=lambda: settings,
                  ytdlp_options=lambda: {"ffmpeg_location": FFMPEG},
                  start_worker=start_worker)  # fmt: skip
    s.start()
    try:
        paused, cancelled, plain = s.add(specs)
        wait_for(
            lambda: all((store.get_job(j).bytes or 0) > 200_000 for j in (paused, cancelled)),
            timeout=30,
            what="downloads under way",
        )
        assert len(s.running) == 3
        s.pause(paused)
        s.cancel(cancelled, delete_files=True)
        wait_for(lambda: store.get_job(paused).state is P, 15, "paused")
        wait_for(lambda: store.get_job(cancelled).state is C, 15, "cancelled")

        out = store.get_job(paused).output
        kept = [p for p in partial_files(out) if p.name.endswith(".part")]
        assert kept and kept[0].stat().st_size > 0
        wait_for(lambda: not partial_files(store.get_job(cancelled).output), 10, "cleanup")

        Media.delay = 0.0
        s.resume(paused)
        assert s.wait_idle(60)
        for jid in (paused, plain):
            job = store.get_job(jid)
            assert job.state is D, job.error
            (entry,) = [h for h in store.history() if h.job_id == jid]
            assert entry.channel == "Local channel" and entry.size == len(media["big.m4a"])
            (final,) = job.files
            assert Path(final).stat().st_size == len(media["big.m4a"])
        assert not partial_files(store.get_job(paused).output)
        assert store.get_job(cancelled).state is C
        names = sorted(p.name for p in (tmp_path / "dl").iterdir())
        assert names == ["Song 0 [localvid000].m4a", "Song 2 [localvid002].m4a"]
        assert not list((tmp_path / "runtime").iterdir())  # job files cleaned up
    finally:
        s.shutdown()
        store.close()


@needs_ffmpeg
def test_app_killed_mid_download_resumes_after_restart(server, media, tmp_path):
    """The M2 exit check: the app dies mid-download, reopens, the user presses
    Resume, and the finished file is byte-for-byte complete."""
    settings = Settings(download_folder=str(tmp_path / "dl"))
    store = Store(tmp_path / "db.sqlite")
    vid = "crashvid000"
    info = make_info(server, media, video=False, audio="big.m4a", video_id=vid, title="Crash")
    workers: list[WorkerProcess] = []

    def start_worker(job_path: Path) -> WorkerProcess:
        job = WorkerJob.read(job_path)
        WorkerJob(job.spec, job.output, job.policy, job.ytdlp_options, info).write(job_path)
        workers.append(WorkerProcess(job_path))
        return workers[-1]

    def scheduler() -> Scheduler:
        return Scheduler(store, tmp_path / "runtime", settings=lambda: settings,
                         ytdlp_options=lambda: {"ffmpeg_location": FFMPEG},
                         start_worker=start_worker)  # fmt: skip

    Media.delay = 0.03
    first = scheduler()
    first.start()
    (jid,) = first.add(
        [JobSpec(video_id=vid, title="Crash", mode=DownloadMode.AUDIO_ONLY, **_NO_TAGS)]
    )
    wait_for(lambda: (store.get_job(jid).bytes or 0) > 300_000, 30, "download under way")
    first.shutdown()  # kills the worker tree, like the app dying...
    store.set_state(jid, R)  # ...but a real crash leaves the row "running"
    (part,) = [p for p in partial_files(store.get_job(jid).output) if p.suffix == ".part"]
    kept = part.stat().st_size

    Media.delay = 0.0
    Media.ranges.clear()
    second = scheduler()
    try:
        assert second.start() == [jid]
        assert store.get_job(jid).state is P
        second.resume(jid)
        assert second.wait_idle(60)
        job = store.get_job(jid)
        assert job.state is D, job.error
        assert Path(job.files[0]).stat().st_size == len(media["big.m4a"])
        assert len(workers) == 2
        assert any(start >= kept for start in Media.ranges)  # continued, not restarted
    finally:
        second.shutdown()
        store.close()


def test_finished_job_goes_to_history_with_channel_and_size(env):
    _, jid, w = _running(env)
    files = [env.tmp / "a.mp4", env.tmp / "a.en.srt"]
    files[0].write_bytes(b"x" * 1000)
    files[1].write_bytes(b"y" * 24)
    w.send("done", files=[str(f) for f in files], channel="Blender")
    w.end(0)
    wait_state(env, jid, D)
    (entry,) = env.store.history()
    assert entry.channel == "Blender" and entry.size == 1024
    assert entry.spec == env.store.get_job(jid).spec and entry.title == "Video 0"
