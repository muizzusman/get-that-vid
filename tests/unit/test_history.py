"""M2.3: download history and its file actions."""

import os
import sys

import pytest

from getthatvid.core.jobspec import DownloadMode, JobSpec
from getthatvid.services.history import (
    History,
    HistoryError,
    item_id_list,
    send_to_recycle_bin,
)
from getthatvid.services.store import JobState, Store

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")


def spec(n: int = 0, **kw) -> JobSpec:
    return JobSpec(video_id=f"vid{n:08d}", title=f"Video {n}", **kw)


class Calls:
    def __init__(self, fail_on=()):
        self.opened, self.revealed, self.recycled = [], [], []
        self.fail_on = set(fail_on)

    def open(self, path):
        self.opened.append(path)

    def reveal(self, path):
        self.revealed.append(path)

    def recycle(self, path):
        if path.name in self.fail_on:
            raise HistoryError(f"{path.name} is open in another app")
        self.recycled.append(path)
        path.unlink()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    yield s
    s.close()


@pytest.fixture
def calls():
    return Calls()


@pytest.fixture
def history(store, calls):
    return History(store, opener=calls.open, revealer=calls.reveal, recycler=calls.recycle)


def finished(store, tmp_path, n=0, *, names=("a.mp4",), make=True, **kw):
    """A job that finished with files *names*; returns the history entry id."""
    jid = store.add_job(spec(n, **kw))
    files = [tmp_path / f"{n}-{name}" for name in names]
    if make:
        for f in files:
            f.write_bytes(b"data")
    return store.complete_job(jid, [str(f) for f in files], channel="Chan", size=4 * len(files))


# --- recording -------------------------------------------------------------------------


def test_complete_job_marks_done_and_records_history_together(store, tmp_path):
    jid = store.add_job(spec(1, max_resolution=720))
    store.update_job(jid, error=None, speed=5.0, eta=3)
    eid = store.complete_job(jid, ["C:/v/a.mp4"], channel="Blender", size=123)
    job = store.get_job(jid)
    assert job.state is JobState.DONE and job.files == ("C:/v/a.mp4",)
    assert job.progress == 100.0 and job.speed is None and job.finished_at
    entry = store.get_history(eid)
    assert (entry.job_id, entry.video_id, entry.title) == (jid, "vid00000001", "Video 1")
    assert (entry.channel, entry.size, entry.files) == ("Blender", 123, ("C:/v/a.mp4",))
    assert entry.spec.max_resolution == 720 and entry.finished_at == job.finished_at


def test_complete_unknown_job_writes_nothing(store):
    with pytest.raises(KeyError):
        store.complete_job(999, ["x"])
    assert store.history() == []


def test_history_survives_clearing_the_queue(store, tmp_path):
    finished(store, tmp_path)
    assert store.clear_finished() == 1
    assert len(store.history()) == 1


def test_unicode_paths_round_trip(store, tmp_path):
    eid = finished(store, tmp_path, names=("Ünïcödé ⧸ 日本語.mp4",))
    (path,) = History.existing_files(store.get_history(eid))
    assert path.name.endswith("日本語.mp4")


# --- open / show in folder -------------------------------------------------------------


def test_open_file_opens_first_existing_file(history, calls, store, tmp_path):
    eid = finished(store, tmp_path, names=("a.mp4", "a.en.srt"))
    assert history.open_file(eid) == tmp_path / "0-a.mp4"
    assert calls.opened == [tmp_path / "0-a.mp4"]


def test_a_moved_video_isnt_replaced_by_its_subtitles(history, calls, store, tmp_path):
    eid = finished(store, tmp_path, names=("a.mp4", "a.en.srt"))
    (tmp_path / "0-a.mp4").unlink()
    assert History.main_file(store.get_history(eid)) is None
    with pytest.raises(HistoryError, match="isn't in its folder any more"):
        history.open_file(eid)
    assert history.show_in_folder(eid) == tmp_path  # the folder it was in
    assert calls.opened == [tmp_path] and calls.revealed == []
    history.delete([eid], delete_files=True)
    assert calls.recycled == [tmp_path / "0-a.en.srt"]  # what's left still goes


def test_open_missing_file_explains(history, calls, store, tmp_path):
    eid = finished(store, tmp_path, make=False)
    with pytest.raises(HistoryError, match="isn't in its folder any more"):
        history.open_file(eid)
    assert calls.opened == []


def test_show_in_folder_selects_the_file(history, calls, store, tmp_path):
    eid = finished(store, tmp_path)
    history.show_in_folder(eid)
    assert calls.revealed == [tmp_path / "0-a.mp4"]


def test_show_in_folder_falls_back_to_the_folder(history, calls, store, tmp_path):
    eid = finished(store, tmp_path, make=False)
    assert history.show_in_folder(eid) == tmp_path
    assert calls.opened == [tmp_path] and calls.revealed == []


def test_show_in_folder_when_folder_is_gone(history, store):
    jid = store.add_job(spec())
    eid = store.complete_job(jid, ["Z:/definitely/not/here/a.mp4"])
    with pytest.raises(HistoryError, match="doesn't exist any more"):
        history.show_in_folder(eid)


def test_unknown_entry(history):
    with pytest.raises(KeyError):
        history.open_file(404)


# --- re-download -----------------------------------------------------------------------


def test_redownload_uses_the_same_options(history, store, tmp_path):
    eid = finished(store, tmp_path, mode=DownloadMode.AUDIO_ONLY, max_abr=128)
    again = history.redownload_spec(eid)
    assert again == spec(0, mode=DownloadMode.AUDIO_ONLY, max_abr=128)


def test_redownload_of_an_entry_without_spec(history, store):
    eid = store.add_history(spec(5), ["x.mp4"])
    store.write(lambda c: c.execute("UPDATE history SET spec = NULL")).result()
    assert history.redownload_spec(eid) == JobSpec(video_id="vid00000005", title="Video 5")


# --- delete ----------------------------------------------------------------------------


def test_delete_entry_keeps_files(history, calls, store, tmp_path):
    eid = finished(store, tmp_path)
    result = history.delete([eid])
    assert result.deleted == [eid] and not result.kept
    assert store.history() == [] and (tmp_path / "0-a.mp4").exists()
    assert calls.recycled == []


def test_delete_with_files_recycles_them(history, calls, store, tmp_path):
    a = finished(store, tmp_path, 1, names=("a.mp4", "a.en.srt"))
    b = finished(store, tmp_path, 2, make=False)  # already gone: nothing to recycle
    result = history.delete([a, b, 999], delete_files=True)
    assert result.deleted == [a, b]
    assert calls.recycled == [tmp_path / "1-a.mp4", tmp_path / "1-a.en.srt"]
    assert store.history() == []


def test_entry_is_kept_when_its_file_cant_be_recycled(store, tmp_path):
    calls = Calls(fail_on={"1-a.mp4"})
    history = History(store, opener=calls.open, revealer=calls.reveal, recycler=calls.recycle)
    a = finished(store, tmp_path, 1)
    b = finished(store, tmp_path, 2)
    result = history.delete([a, b], delete_files=True)
    assert result.deleted == [b] and "open in another app" in result.kept[a]
    assert [h.id for h in store.history()] == [a]


# --- the real Windows shell ---------------------------------------------------------------


@windows_only
def test_shell_finds_existing_files_only(tmp_path):
    import ctypes

    f = tmp_path / "a, b [x].mp4"  # commas break "explorer /select,"; the shell API doesn't care
    f.write_bytes(b"x")
    pidl = item_id_list(f)
    assert pidl
    ctypes.WinDLL("shell32").ILFree(ctypes.c_void_p(pidl))
    assert item_id_list(tmp_path / "missing.mp4") is None


@windows_only
@pytest.mark.skipif(not os.environ.get("CI"), reason="puts a file in the Recycle Bin; CI only")
def test_send_to_recycle_bin_really_recycles(tmp_path):
    f = tmp_path / "getthatvid recycle test, ünïcode.txt"
    f.write_text("delete me", encoding="utf-8")
    send_to_recycle_bin(f)
    assert not f.exists()


@windows_only
def test_recycle_reports_failure(tmp_path):
    with pytest.raises(HistoryError):
        send_to_recycle_bin(tmp_path / "does-not-exist.txt")
