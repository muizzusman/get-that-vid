"""M2.1: the SQLite queue/history store."""

import sqlite3
import threading
import time

import pytest

from getthatvid.core.errors import ErrorCode, classify
from getthatvid.core.filenames import OutputName
from getthatvid.core.jobspec import DownloadMode, JobSpec
from getthatvid.services.store import (
    MIGRATIONS,
    SCHEMA_VERSION,
    JobState,
    Store,
    StoreError,
    migrate,
    schema_version,
)


def spec(n: int = 0, **kw) -> JobSpec:
    return JobSpec(video_id=f"vid{n:08d}", title=f"Video {n}", **kw)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "getthatvid.db")
    yield s
    s.close()


# --- migrations ------------------------------------------------------------------------


def test_new_database_is_at_current_schema_and_wal(store):
    rows = store.read("PRAGMA user_version")
    assert rows[0][0] == SCHEMA_VERSION == len(MIGRATIONS)
    assert store.read("PRAGMA journal_mode")[0][0] == "wal"
    tables = {r[0] for r in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "history"} <= tables


def test_migrations_run_in_order_and_only_once(tmp_path):
    calls = []

    def m0(conn):
        calls.append(0)
        conn.execute("CREATE TABLE a (x)")

    def m1(conn):
        calls.append(1)
        conn.execute("ALTER TABLE a ADD COLUMN y")

    conn = sqlite3.connect(tmp_path / "m.db", isolation_level=None)
    assert migrate(conn, [m0]) == 1
    assert migrate(conn, [m0, m1]) == 2
    assert migrate(conn, [m0, m1]) == 2
    assert calls == [0, 1]
    assert schema_version(conn) == 2
    conn.close()


def test_failed_migration_rolls_back_to_last_good_version(tmp_path):
    def m0(conn):
        conn.execute("CREATE TABLE a (x)")

    def broken(conn):
        conn.execute("CREATE TABLE b (x)")
        raise RuntimeError("boom")

    conn = sqlite3.connect(tmp_path / "m.db", isolation_level=None)
    with pytest.raises(RuntimeError):
        migrate(conn, [m0, broken])
    assert schema_version(conn) == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert "a" in tables and "b" not in tables
    conn.close()


def test_database_from_newer_app_is_refused_untouched(tmp_path):
    path = tmp_path / "getthatvid.db"
    Store(path).close()
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 5}")
    conn.close()
    with pytest.raises(StoreError, match="newer version"):
        Store(path)
    conn = sqlite3.connect(path)
    assert schema_version(conn) == SCHEMA_VERSION + 5
    conn.close()


def test_corrupt_file_is_set_aside_and_replaced(tmp_path):
    path = tmp_path / "getthatvid.db"
    path.write_bytes(b"this is not a database at all" * 100)
    with Store(path) as s:
        assert s.add_job(spec()) == 1
    backups = list(tmp_path.glob("getthatvid.db.corrupt-*"))
    assert len(backups) == 1 and backups[0].read_bytes().startswith(b"this is not")


def test_data_survives_reopen(tmp_path):
    path = tmp_path / "getthatvid.db"
    with Store(path) as s:
        jid = s.add_job(spec(1))
        s.set_state(jid, JobState.RUNNING)
    with Store(path) as s:
        job = s.get_job(jid)
        assert job.spec == spec(1) and job.state is JobState.RUNNING


# --- performance -----------------------------------------------------------------------


def test_1000_jobs_insert_in_under_a_second(store):
    specs = [spec(i, mode=DownloadMode.AUDIO_ONLY, playlist_id="PLx") for i in range(1000)]
    start = time.perf_counter()
    ids = store.add_jobs(specs)
    elapsed = time.perf_counter() - start
    assert len(ids) == 1000 and len(set(ids)) == 1000
    assert elapsed < 1.0, f"{elapsed:.3f}s"
    assert store.counts()[JobState.QUEUED] == 1000


def test_1000_single_inserts_are_still_quick(store):
    start = time.perf_counter()
    for i in range(1000):
        store.add_job(spec(i))
    assert time.perf_counter() - start < 5.0  # one transaction each, WAL + NORMAL sync


# --- jobs -------------------------------------------------------------------------------


def test_job_round_trip_with_everything(store, tmp_path):
    jid = store.add_job(spec(1, max_resolution=720))
    out = OutputName(tmp_path, ("Folder", "Video 1 [vid00000001]"), "mp4")
    err = classify("ERROR: unable to download video data: HTTP Error 429: Too Many Requests")
    store.update_job(jid, output=out, files=[str(tmp_path / "a.mp4")], error=err, attempts=2)
    job = store.get_job(jid)
    assert job.output == out
    assert job.files == (str(tmp_path / "a.mp4"),)
    assert job.error == err and job.error.code is ErrorCode.RATE_LIMITED
    assert job.attempts == 2
    assert job.spec.max_resolution == 720
    assert job.title == "Video 1"


def test_queue_order_and_filters(store):
    ids = store.add_jobs([spec(i) for i in range(5)])
    store.set_state(ids[1], JobState.DONE)
    store.set_state(ids[3], JobState.PAUSED)
    assert [j.id for j in store.jobs()] == ids
    assert [j.id for j in store.jobs([JobState.QUEUED])] == [ids[0], ids[2], ids[4]]
    assert [j.id for j in store.next_queued(2)] == [ids[0], ids[2]]
    counts = store.counts()
    assert counts[JobState.QUEUED] == 3 and counts[JobState.DONE] == 1
    assert counts[JobState.FAILED] == 0


def test_state_timestamps_and_error_clearing(store):
    jid = store.add_job(spec())
    store.set_state(jid, JobState.RUNNING)
    running = store.get_job(jid)
    assert running.started_at and running.finished_at is None
    err = classify("ERROR: Did not get any data blocks")
    store.set_state(jid, JobState.FAILED, error=err)
    failed = store.get_job(jid)
    assert failed.error.code is ErrorCode.NETWORK and failed.finished_at and failed.is_finished
    store.set_state(jid, JobState.QUEUED)  # retry
    assert store.get_job(jid).error is None
    store.set_state(jid, JobState.DONE, files=["C:/x.mp4"])
    assert store.get_job(jid).files == ("C:/x.mp4",)


def test_unknown_job_and_field(store):
    with pytest.raises(KeyError):
        store.update_job(999, phase="x")
    jid = store.add_job(spec())
    with pytest.raises(KeyError, match="Unknown job field"):
        store.update_job(jid, nonsense=1)


def test_move_and_reorder(store):
    a, b, c, d = store.add_jobs([spec(i) for i in range(4)])
    store.move(d, before=b)
    assert [j.id for j in store.jobs()] == [a, d, b, c]
    store.move(a)  # to the end
    assert [j.id for j in store.jobs()] == [d, b, c, a]
    store.move(c, before=d)  # to the front
    assert [j.id for j in store.jobs()] == [c, d, b, a]
    store.reorder([a, b])
    assert [j.id for j in store.jobs()] == [a, b, c, d]
    for _ in range(60):  # repeated halving still keeps a strict order
        store.move(d, before=b)
        store.move(b, before=d)
    assert len({j.position for j in store.jobs()}) == 4


def test_delete_and_clear_finished(store):
    ids = store.add_jobs([spec(i) for i in range(4)])
    store.set_state(ids[0], JobState.DONE)
    store.set_state(ids[1], JobState.CANCELLED)
    store.set_state(ids[2], JobState.FAILED)
    assert store.clear_finished() == 3
    assert [j.id for j in store.jobs()] == [ids[3]]
    store.delete_jobs([ids[3]])
    assert store.jobs() == []


def test_interrupted_jobs_become_paused(tmp_path):
    path = tmp_path / "getthatvid.db"
    with Store(path) as s:
        a, b = s.add_jobs([spec(1), spec(2)])
        s.set_state(a, JobState.RUNNING)
        s.report_progress(a, phase="downloading_video", progress=40.0, speed=1e6, eta=9)
    with Store(path) as s:  # "the app crashed and restarted"
        assert s.reset_interrupted() == [a]
        job = s.get_job(a)
        assert job.state is JobState.PAUSED and job.progress == 40.0
        assert job.speed is None and job.eta is None
        assert s.get_job(b).state is JobState.QUEUED


# --- progress: fire-and-forget, coalesced, from many threads ----------------------------


def test_progress_is_coalesced_and_newest_wins(store):
    jid = store.add_job(spec())
    for pct in range(1, 501):
        store.report_progress(jid, phase="downloading_video", progress=float(pct), bytes=pct)
    store.flush()
    job = store.get_job(jid)
    assert (job.phase, job.progress, job.bytes) == ("downloading_video", 500.0, 500)


def test_progress_for_deleted_job_is_ignored(store):
    jid = store.add_job(spec())
    store.delete_jobs([jid])
    store.report_progress(jid, progress=5.0)
    store.flush()  # no exception


def test_concurrent_writers_and_readers(store):
    ids = store.add_jobs([spec(i) for i in range(8)])
    errors = []

    def writer(jid):
        try:
            for p in range(200):
                store.report_progress(jid, progress=float(p))
            store.set_state(jid, JobState.DONE)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def reader():
        try:
            for _ in range(200):
                store.jobs()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in ids]
    threads += [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    store.flush()
    assert errors == []
    assert store.counts()[JobState.DONE] == 8


def test_write_errors_reach_the_caller_and_roll_back(store):
    jid = store.add_job(spec())

    def bad(conn):
        conn.execute("UPDATE jobs SET title = 'changed' WHERE id = ?", (jid,))
        raise ValueError("nope")

    with pytest.raises(ValueError):
        store.write(bad).result()
    assert store.get_job(jid).spec.title == "Video 0"
    assert store.read("SELECT title FROM jobs WHERE id = ?", (jid,))[0][0] == "Video 0"


def test_closed_store_refuses_writes(tmp_path):
    s = Store(tmp_path / "x.db")
    s.close()
    s.close()  # idempotent
    with pytest.raises(StoreError):
        s.add_job(spec())


# --- history ----------------------------------------------------------------------------


def test_history_add_search_delete(store):
    old = store.add_history(spec(1), ["C:/a.mp4"], channel="Blender", size=10, finished_at=100)
    new = store.add_history(spec(2), ["C:/b.mp3"], channel="Other", size=20, finished_at=200)
    assert [h.id for h in store.history()] == [new, old]  # newest first
    assert [h.id for h in store.history(search="blend")] == [old]
    assert [h.id for h in store.history(search="vid00000002")] == [new]
    entry = store.history()[0]
    assert entry.files == ("C:/b.mp3",) and entry.spec == spec(2) and entry.size == 20
    store.delete_history([old])
    assert [h.id for h in store.history()] == [new]


def test_history_paging(store):
    for i in range(30):
        store.add_history(spec(i), [], finished_at=float(i))
    page = store.history(limit=10, offset=10)
    assert [h.finished_at for h in page] == [float(i) for i in range(19, 9, -1)]
