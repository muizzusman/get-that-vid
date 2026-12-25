"""M2.2: the scheduler running real worker processes against the local media server."""

from pathlib import Path

from getthatvid.config import Settings
from getthatvid.core.jobspec import DownloadMode, JobSpec
from getthatvid.core.worker import WorkerJob
from getthatvid.core.worker_client import WorkerProcess
from getthatvid.services.history import History
from getthatvid.services.scheduler import Scheduler, partial_files
from getthatvid.services.store import Store
from localyt import FFMPEG, Media, make_info, needs_ffmpeg
from test_scheduler import _NO_TAGS, C, D, P, R, wait_for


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


@needs_ffmpeg
def test_deleting_from_history_takes_separate_subtitles_too(server, media, tmp_path):
    settings = Settings(download_folder=str(tmp_path / "dl"))
    store = Store(tmp_path / "db.sqlite")
    vid = "subtitles00"
    info = make_info(server, media, video_id=vid, title="Subs", subtitles={"en": "en.vtt"})

    def start_worker(job_path: Path) -> WorkerProcess:
        job = WorkerJob.read(job_path)
        WorkerJob(job.spec, job.output, job.policy, job.ytdlp_options, info).write(job_path)
        return WorkerProcess(job_path)

    s = Scheduler(store, tmp_path / "runtime", settings=lambda: settings,
                  ytdlp_options=lambda: {"ffmpeg_location": FFMPEG},
                  start_worker=start_worker)  # fmt: skip
    s.start()
    try:
        s.add([JobSpec(video_id=vid, title="Subs", subtitles=("manual:en",),
                       embed_subtitles=False)])  # fmt: skip
        assert s.wait_idle(60)
        (entry,) = store.history()
        names = [Path(f).name for f in entry.files]
        assert names == ["Subs [subtitles00].mp4", "Subs [subtitles00].en.srt"]
        assert entry.size == sum(Path(f).stat().st_size for f in entry.files)
        # Path.unlink stands in for the Recycle Bin.
        result = History(store, recycler=Path.unlink).delete([entry.id], delete_files=True)
        assert result.deleted == [entry.id]
        assert not list((tmp_path / "dl").iterdir())
    finally:
        s.shutdown()
        store.close()
