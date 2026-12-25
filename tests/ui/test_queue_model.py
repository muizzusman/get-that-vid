"""M3.5: what a queue row says, overall progress, and the table model."""

import pytest
from PySide6.QtCore import QModelIndex, QPersistentModelIndex

from getthatvid.core.errors import ErrorCode, ErrorInfo
from getthatvid.core.jobspec import AudioOutput, ClipRange, DownloadMode, JobSpec
from getthatvid.services.store import JobState, Store
from getthatvid.ui.queue_model import (
    COL_STATUS,
    COL_TITLE,
    MIME,
    Action,
    QueueModel,
    QueueRow,
    actions_for,
    choice_label,
    job_fraction,
    overall,
    row_actions,
    status_text,
)

Q, R, P, D, F, C = (JobState.QUEUED, JobState.RUNNING, JobState.PAUSED, JobState.DONE,
                    JobState.FAILED, JobState.CANCELLED)  # fmt: skip


def spec(n: int = 0, **kw) -> JobSpec:
    return JobSpec(video_id=f"vid{n:08d}", title=f"Video {n}", **kw)


def row(state=R, n=0, **kw) -> QueueRow:
    s = kw.pop("spec", None) or spec(n)
    return QueueRow(id=n, spec=s, state=state, **kw)


# --- labels ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("s", "label"),
    [
        (spec(), "Best"),
        (spec(max_resolution=720), "720p"),
        (spec(mode=DownloadMode.VIDEO_ONLY, max_resolution=480), "480p · no sound"),
        (spec(mode=DownloadMode.AUDIO_ONLY, audio_output=AudioOutput.MP3), "Audio · MP3"),
        (spec(mode=DownloadMode.AUDIO_ONLY), "Audio"),
        (spec(clip=ClipRange(60, 90), playlist_title="Mix"), "Best · 1:00–1:30 · Mix"),
    ],
)
def test_choice_label(s, label):
    assert choice_label(s) == label


def test_job_fraction_moves_forward_across_phases():
    video = [
        job_fraction(row(phase="downloading_video", progress=50)),
        job_fraction(row(phase="downloading_video", progress=100)),
        job_fraction(row(phase="downloading_audio", progress=0)),
        job_fraction(row(phase="downloading_audio", progress=100)),
        job_fraction(row(phase="merging", progress=None)),
        job_fraction(row(D)),
    ]
    assert video == pytest.approx([0.425, 0.85, 0.85, 0.95, 0.95, 1.0])
    audio = row(phase="downloading_audio", progress=50, spec=spec(mode=DownloadMode.AUDIO_ONLY))
    assert job_fraction(audio) == pytest.approx(0.475)
    assert job_fraction(row(Q)) == 0 and job_fraction(row(phase="probing")) == 0


def test_status_text():
    running = row(phase="downloading_video", progress=42.4, bytes=4_200_000,
                  total_bytes=10_000_000, speed=1_500_000, eta=4)  # fmt: skip
    text = status_text(running)
    assert text.startswith("Downloading video · 42% · ")
    assert " of " in text and text.count(" · ") >= 4
    assert status_text(row(phase="probing", progress=0)) == "Starting"
    assert status_text(row(Q)) == "Waiting"
    assert status_text(row(P, phase="downloading_video", progress=50)) == "Paused · 42%"
    assert status_text(row(P)) == "Paused"
    assert status_text(row(D)) == "Done"
    assert status_text(row(D, total_bytes=2048)).startswith("Done · ")
    err = ErrorInfo.from_dict({"code": ErrorCode.PRIVATE})
    assert status_text(row(F, error=err)) == err.title
    assert status_text(row(F)) == "Failed"
    assert status_text(row(C)) == "Cancelled"
    retrying = row(Q, error=ErrorInfo.from_dict({"code": ErrorCode.NETWORK}), retry_in=5)
    assert status_text(retrying).startswith("Will try again soon · ")


def test_row_and_menu_actions():
    assert row_actions(R) == (Action.PAUSE, Action.CANCEL)
    assert row_actions(P) == (Action.RESUME, Action.CANCEL)
    assert row_actions(F) == (Action.RETRY, Action.REMOVE)
    assert row_actions(D) == (Action.OPEN, Action.SHOW)
    assert actions_for([row(R), row(D, n=1)]) == {
        Action.PAUSE, Action.CANCEL, Action.REMOVE, Action.OPEN, Action.SHOW}  # fmt: skip
    assert actions_for([]) == set()


def test_overall_counts_and_batch_progress():
    rows = [
        row(R, 1, phase="downloading_video", progress=100),  # 0.85
        row(Q, 2),
        row(D, 3),
        row(F, 4),  # failures and cancels aren't part of the batch's progress
        row(C, 5),
        row(P, 6),
    ]
    o = overall(rows)
    assert (o.running, o.queued, o.paused, o.failed) == (1, 1, 1, 1)
    assert o.fraction == pytest.approx((0.85 + 0 + 1 + 0) / 4)
    assert o.active
    idle = overall([row(D, 1), row(F, 2)])
    assert idle.fraction is None and not idle.active


# --- model ------------------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    yield s
    s.close()


@pytest.fixture
def model(qtbot, store):
    m = QueueModel(store)
    store.add_jobs([spec(1), spec(2), spec(3)])
    m.reload()
    return m


def ids(m):
    return [r.id for r in m.rows]


def test_reload_and_data(model):
    assert model.rowCount() == 3 and model.columnCount() == 3
    assert model.index(0, COL_TITLE).data() == "Video 1"
    assert model.index(0, COL_STATUS).data() == "Waiting"
    assert "watch?v=vid00000001" in model.index(0, COL_TITLE).data(3)  # tooltip
    assert model.rowCount(model.index(0, 0)) == 0


def test_events_update_rows_and_totals(qtbot, model, store):
    totals = []
    model.totals_changed.connect(totals.append)
    with qtbot.waitSignal(model.dataChanged):
        model.apply(1, "state", {"state": R, "error": None})
    model.apply(1, "progress", {"phase": "downloading_video", "progress": 50, "speed": 1000})
    r = model.get(1)
    assert (r.state, r.phase, r.progress, r.speed) == (R, "downloading_video", 50, 1000)
    assert totals[-1].running == 1 and totals[-1].fraction > 0
    model.apply(1, "state", {"state": P, "error": None})
    assert model.get(1).speed is None and model.get(1).progress == 50  # kept for "Paused · x%"
    store.set_state(1, D, files=["C:/x/Video 1.mp4"])
    model.apply(1, "state", {"state": D, "error": None})
    assert model.get(1).files == ("C:/x/Video 1.mp4",)
    err = ErrorInfo.from_dict({"code": ErrorCode.PRIVATE})
    model.apply(2, "state", {"state": F, "error": err.to_dict()})
    assert model.get(2).error == err
    model.apply(2, "log", {"line": "ignored"})
    model.apply(99, "progress", {"progress": 1})  # unknown job: ignored


def test_requeue_clears_progress_but_an_auto_retry_keeps_it(model):
    model.apply(1, "progress", {"phase": "downloading_video", "progress": 30})
    model.apply(1, "state", {"state": Q, "error": None, "retry_in": 4.0})
    assert model.get(1).progress == 30 and model.get(1).retry_in == 4.0
    model.apply(1, "state", {"state": Q, "error": None})
    assert model.get(1).progress is None and model.get(1).phase is None


def test_new_jobs_are_inserted_in_queue_order(qtbot, model, store):
    (new,) = store.add_jobs([spec(4)])
    with qtbot.waitSignal(model.rowsInserted):
        model.apply(new, "state", {"state": Q, "error": None})
    assert ids(model) == [1, 2, 3, new]
    store.move(new, before=2)
    (other,) = store.add_jobs([spec(5)])
    store.move(other, before=1)
    model.apply(other, "state", {"state": Q, "error": None})
    assert ids(model)[0] == other


def test_drop_ids_and_finished(model):
    model.apply(2, "state", {"state": D, "error": None})
    model.apply(3, "state", {"state": C, "error": None})
    model.drop_finished()
    assert ids(model) == [1]
    model.drop_ids([1, 42])
    assert ids(model) == [] and model.row_of(1) is None


def test_move_ids_keeps_order_and_persistent_indexes(qtbot, model, store):
    (four,) = store.add_jobs([spec(4)])
    model.reload()
    keep = QPersistentModelIndex(model.index(2, 0))  # job 3
    with qtbot.waitSignal(model.rows_reordered) as sig:
        model.move_ids([4, 1], 0)  # job 1 keeps its place ahead of job 4
    assert ids(model) == [1, 4, 2, 3] == sig.args[0]
    assert keep.row() == 3 and model.rows[keep.row()].id == 3
    model.move_ids([1], len(model.rows))
    assert ids(model) == [4, 2, 3, 1]
    model.move_ids([2, 3], 2)  # onto themselves: lands after them
    assert ids(model) == [4, 2, 3, 1]
    assert four == 4


def test_drag_and_drop_reorders(model):
    mime = model.mimeData([model.index(2, 0), model.index(2, 1)])
    assert bytes(mime.data(MIME).data()) == b"3"
    assert model.mimeTypes() == [MIME]
    moved = model.dropMimeData(mime, model.supportedDropActions(), 0, 0, QModelIndex())
    assert moved is False  # the model moved them itself
    assert ids(model) == [3, 1, 2]
    model.dropMimeData(model.mimeData([model.index(0, 0)]), model.supportedDropActions(),
                       -1, 0, QModelIndex())  # fmt: skip
    assert ids(model) == [1, 2, 3]  # dropped on empty space: to the end
