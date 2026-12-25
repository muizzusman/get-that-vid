"""M3.5: the Queue tab against a real Scheduler and Store, with fake workers."""

import random

import pytest
from PySide6.QtCore import QEvent, QItemSelectionModel, QPoint, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QStyleOptionViewItem

from getthatvid.config import Settings
from getthatvid.services.scheduler import Scheduler
from getthatvid.services.store import JobState, Store
from getthatvid.ui.main_window import MainWindow
from getthatvid.ui.queue_model import COL_ACTIONS, Action, QueueBridge, QueueModel
from getthatvid.ui.queue_view import QueueController, QueueView, attach_queue
from getthatvid.ui.taskbar import TaskbarState
from test_scheduler import Fakes, spec

Q, R, P, D, F, C = (JobState.QUEUED, JobState.RUNNING, JobState.PAUSED, JobState.DONE,
                    JobState.FAILED, JobState.CANCELLED)  # fmt: skip


class FakeTaskbar:
    def __init__(self):
        self.calls = []

    def set(self, state, fraction=None):
        self.calls.append((state, fraction))


class Env:
    pass


@pytest.fixture
def env(qtbot, tmp_path):
    settings = Settings(download_folder=str(tmp_path / "dl"), parallel_downloads=1,
                        playlist_delay_min_s=0.0, playlist_delay_max_s=0.0)  # fmt: skip
    store = Store(tmp_path / "db.sqlite")
    fakes = Fakes()
    bridge = QueueBridge()
    scheduler = Scheduler(store, tmp_path / "runtime", settings=lambda: settings,
                          start_worker=fakes, listener=bridge.post, rng=random.Random(1),
                          backoff=lambda err, attempt, rng: 0.01)  # fmt: skip
    model = QueueModel(store)
    bridge.event.connect(model.apply)
    scheduler.start()
    model.reload()
    view = QueueView(model)
    qtbot.addWidget(view)
    view.resize(900, 400)
    e = Env()
    e.opened, e.shown, e.messages, e.activity, e.asked = [], [], [], [], []
    e.answer = True

    def confirm(_parent, n):
        e.asked.append(n)
        return e.answer

    e.taskbar = FakeTaskbar()
    e.ctl = QueueController(view, scheduler, opener=e.opened.append, revealer=e.shown.append,
                            confirm_stop=confirm, status=e.messages.append,
                            activity=lambda r, q: e.activity.append((r, q)),
                            taskbar=e.taskbar)  # type: ignore[arg-type]  # fmt: skip
    e.store, e.fakes, e.scheduler, e.model, e.view, e.tmp = (
        store, fakes, scheduler, model, view, tmp_path)  # fmt: skip
    yield e
    e.ctl.wait()
    scheduler.shutdown(timeout=5)
    store.close()


def add(env, *ns):
    return env.scheduler.add([spec(n) for n in ns])


def wait_state(qtbot, env, jid, state):
    def there():
        r = env.model.get(jid)
        return r is not None and r.state is state

    qtbot.waitUntil(there, timeout=5000)


def select(view, row):
    # Not selectRow(): it reads the keyboard modifiers, which other tests can leave set.
    flags = QItemSelectionModel.SelectionFlag
    view.table.selectionModel().select(view.model.index(row, 0), flags.ClearAndSelect | flags.Rows)


def ids(env):
    return [r.id for r in env.model.rows]


def test_empty_state_then_rows(qtbot, env):
    assert env.view._stack.currentIndex() == 0
    assert not env.view.clear_button.isVisibleTo(env.view)
    add(env, 1, 2)
    qtbot.waitUntil(lambda: len(env.model.rows) == 2, timeout=5000)
    assert env.view._stack.currentIndex() == 1
    assert env.view.clear_button.isVisibleTo(env.view)
    wait_state(qtbot, env, 1, R)
    assert "1 downloading" in env.view.summary.text() and "1 waiting" in env.view.summary.text()
    assert env.activity[-1] == (1, 1)


def test_progress_reaches_the_row_and_the_taskbar(qtbot, env):
    (jid,) = add(env, 1)
    w = env.fakes.worker(jid)
    w.send("progress", phase="downloading_video", pct=50.0, speed=2_000_000, eta=10)
    qtbot.waitUntil(lambda: env.model.get(jid).progress == 50.0, timeout=5000)
    state, frac = env.taskbar.calls[-1]
    assert state is TaskbarState.NORMAL and frac == pytest.approx(0.425)
    assert "50%" in env.view.summary.text() or "42%" in env.view.summary.text()
    out = env.tmp / "Video 1.mp4"
    out.write_bytes(b"x")
    w.succeed(str(out))
    wait_state(qtbot, env, jid, D)
    assert env.model.get(jid).files == (str(out),)
    assert env.model.get(jid).total_bytes == 1  # the saved file, not the last stream
    assert env.taskbar.calls[-1][0] is TaskbarState.NONE
    assert env.view.clear_button.isEnabled()


def test_row_buttons_pause_resume_cancel_retry(qtbot, env):
    a, b = add(env, 1, 2)
    env.fakes.worker(a)
    env.ctl.run(Action.PAUSE, [a])
    wait_state(qtbot, env, a, P)
    assert env.taskbar.calls[-1][0] in (TaskbarState.NORMAL, TaskbarState.PAUSED)
    env.ctl.run(Action.PAUSE, [b])  # waiting jobs can be paused too
    wait_state(qtbot, env, b, P)
    assert env.taskbar.calls[-1][0] is TaskbarState.PAUSED
    env.ctl.run(Action.RESUME, [a, b])
    wait_state(qtbot, env, a, R)
    env.ctl.run(Action.CANCEL, [b])
    wait_state(qtbot, env, b, C)
    env.ctl.run(Action.RETRY, [b])
    wait_state(qtbot, env, b, Q)
    env.ctl.run(Action.RESUME, [b])  # not paused: ignored, no error


def test_clear_finished_removes_done_failed_and_cancelled(qtbot, env):
    from getthatvid.core.errors import ErrorCode

    a, b, c, d = add(env, 1, 2, 3, 4)
    env.fakes.worker(a).succeed()
    env.scheduler.settings = None
    env.fakes.worker(b).fail(ErrorCode.PRIVATE)  # not retried
    wait_state(qtbot, env, b, F)
    env.ctl.run(Action.CANCEL, [c])
    wait_state(qtbot, env, c, C)
    env.ctl.run(Action.PAUSE, [d])
    qtbot.waitUntil(lambda: env.model.get(d).state in (P, R), timeout=5000)
    env.view.clear_button.click()
    assert ids(env) == [d]
    assert [j.id for j in env.store.jobs()] == [d]
    assert env.messages[-1] == "Cleared 3 finished downloads"


def test_remove_asks_before_stopping_unfinished_downloads(qtbot, env):
    a, b = add(env, 1, 2)
    env.fakes.worker(a)
    env.answer = False
    env.ctl.remove([a, b])
    assert env.asked == [2] and ids(env) == [a, b]
    env.answer = True
    with qtbot.waitSignal(env.ctl.removed, timeout=10_000):
        env.ctl.remove([a, b])
    assert ids(env) == [] and env.store.jobs() == []


def test_removing_finished_jobs_doesnt_ask(qtbot, env):
    (a,) = add(env, 1)
    env.ctl.run(Action.CANCEL, [a])
    wait_state(qtbot, env, a, C)
    with qtbot.waitSignal(env.ctl.removed, timeout=5000):
        env.ctl.run(Action.REMOVE, [a])
    assert env.asked == [] and ids(env) == []


def test_open_and_show_in_folder(qtbot, env):
    (a,) = add(env, 1)
    out = env.tmp / "Video 1.mp4"
    out.write_bytes(b"x")
    env.fakes.worker(a).succeed(str(out))
    wait_state(qtbot, env, a, D)
    env.ctl.run(Action.OPEN, [a])
    env.ctl.run(Action.SHOW, [a])
    assert env.opened == [out] and env.shown == [out]
    env.view.table.doubleClicked.emit(env.model.index(0, 0))
    assert env.opened == [out, out]
    out.unlink()
    env.ctl.run(Action.OPEN, [a])
    assert "isn't there any more" in env.messages[-1]


def test_open_never_falls_back_to_the_subtitles(qtbot, env):
    (a,) = add(env, 1)
    video, srt = env.tmp / "Video 1.mp4", env.tmp / "Video 1.en.srt"
    video.write_bytes(b"x")
    srt.write_bytes(b"x")
    env.fakes.worker(a).succeed(str(video), str(srt))
    wait_state(qtbot, env, a, D)
    video.unlink()
    env.ctl.run(Action.OPEN, [a])
    assert env.opened == [] and "isn't there any more" in env.messages[-1]


def test_drag_order_reaches_the_scheduler(qtbot, env):
    env.scheduler.pause_all()  # keep everything waiting
    a, b, c = add(env, 1, 2, 3)
    qtbot.waitUntil(lambda: len(env.model.rows) == 3, timeout=5000)
    env.ctl.move_to([c], top=True)
    assert ids(env) == [c, a, b]
    assert [j.id for j in env.store.jobs()] == [c, a, b]
    env.ctl.move_to([c], top=False)
    assert [j.id for j in env.store.jobs()] == [a, b, c]


def test_pause_all_and_resume_all(qtbot, env):
    a, b = add(env, 1, 2)
    env.fakes.worker(a)
    env.view.pause_all_button.click()
    wait_state(qtbot, env, a, P)
    wait_state(qtbot, env, b, P)
    assert env.view.resume_all_button.isEnabled() and not env.view.pause_all_button.isEnabled()
    env.view.resume_all_button.click()
    wait_state(qtbot, env, a, R)
    assert not env.view.resume_all_button.isEnabled()


def test_resume_all_stays_available_while_held(qtbot, env):
    env.scheduler.pause_all()
    (a,) = add(env, 1)
    qtbot.waitUntil(lambda: env.model.get(a) is not None, timeout=5000)
    assert env.view.resume_all_button.isEnabled()  # nothing paused, but nothing starts
    env.view.resume_all_button.click()
    wait_state(qtbot, env, a, R)


def test_context_menu_matches_the_selection(qtbot, env):
    env.scheduler.pause_all()
    a, b = add(env, 1, 2)
    qtbot.waitUntil(lambda: len(env.model.rows) == 2, timeout=5000)
    env.ctl.run(Action.RESUME, [a])  # not paused: no-op
    env.ctl.run(Action.CANCEL, [b])
    wait_state(qtbot, env, b, C)
    menu = env.ctl.build_menu([a, b])
    enabled = {act.text(): act.isEnabled() for act in menu.actions() if act.text()}
    assert enabled["Pause"] and enabled["Retry"] and enabled["Cancel"]
    assert not enabled["Resume"] and not enabled["Open"]
    assert enabled["Copy links"] and enabled["Move to top"]
    next(act for act in menu.actions() if act.text() == "Copy links").trigger()
    assert QGuiApplication.clipboard().text().splitlines() == [
        "https://www.youtube.com/watch?v=vid00000001",
        "https://www.youtube.com/watch?v=vid00000002",
    ]
    next(act for act in menu.actions() if act.text() == "Retry").trigger()
    wait_state(qtbot, env, b, Q)


def _click(view, row, x_from_right):
    table = view.table
    rect = table.visualRect(env_index := view.model.index(row, COL_ACTIONS))
    pos = QPointF(rect.right() - x_from_right, rect.center().y())
    opt = QStyleOptionViewItem()
    opt.rect = rect
    opt.font = table.font()
    opt.widget = table
    for kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
        ev = QMouseEvent(kind, pos, pos, Qt.MouseButton.LeftButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)  # fmt: skip
        view.actions_delegate.editorEvent(ev, view.model, opt, env_index)


def test_clicking_a_drawn_button(qtbot, env):
    env.view.show()
    (a,) = add(env, 1)
    env.fakes.worker(a)
    wait_state(qtbot, env, a, R)
    clicks = []
    env.view.actions_delegate.clicked.connect(lambda j, act: clicks.append((j, act)))
    _click(env.view, 0, 20)  # the right-hand button: Cancel
    assert clicks == [(a, "cancel")]
    wait_state(qtbot, env, a, C)
    rect = env.view.table.visualRect(env.model.index(0, COL_ACTIONS))
    assert env.view.actions_delegate.hit(
        _opt(env.view, rect), env.model.index(0, COL_ACTIONS), QPoint(rect.left() + 1, 1)
    ) is None  # fmt: skip


def _opt(view, rect):
    opt = QStyleOptionViewItem()
    opt.rect = rect
    opt.font = view.table.font()
    return opt


# --- in the window ----------------------------------------------------------------------------


def test_attach_queue_puts_it_in_the_window(qtbot, env):
    window = MainWindow()
    qtbot.addWidget(window)
    ctl = attach_queue(window, env.model, env.scheduler, confirm_stop=lambda *_: True)
    view = ctl.view
    assert window.jobs_tabs.widget(0) is view and window.jobs_tabs.tabText(0) == "Queue"
    env.scheduler.pause_all()
    a, b = add(env, 1, 2)
    qtbot.waitUntil(lambda: len(env.model.rows) == 2, timeout=5000)
    assert window.activity_label.text() == "2 queued"
    select(view, 0)
    window.pause_toggle_requested.emit()  # Space
    wait_state(qtbot, env, a, P)
    window.jobs_tabs.setCurrentIndex(1)
    window.remove_requested.emit()  # Del on the History tab: not the queue's
    assert ids(env) == [a, b]
    window.jobs_tabs.setCurrentIndex(0)
    select(view, 0)
    with qtbot.waitSignal(ctl.removed, timeout=5000):
        window.remove_requested.emit()
    assert ids(env) == [b]
    ctl.wait()


def test_a_recording_row_offers_stop(qtbot, env):
    """M4.4: a live recording shows Stop (keep it) next to Cancel."""
    from getthatvid.ui.queue_view import queue_buttons

    env.view.show()
    (a,) = add(env, 1)
    w = env.fakes.worker(a)
    wait_state(qtbot, env, a, R)
    w.send("progress", phase="recording", pct=None, bytes=2048, total=None, speed=None, eta=9.0)
    qtbot.waitUntil(lambda: env.model.get(a).phase == "recording", timeout=5000)
    assert env.model.get(a).eta == 9.0
    assert [k for k, _ in queue_buttons(env.model.index(0, COL_ACTIONS))[1]] == ["stop", "cancel"]
    menu = env.ctl.build_menu([a])
    stop = next(act for act in menu.actions() if act.text() == "Stop recording (keep it)")
    qtbot.waitUntil(lambda: env.scheduler._runs[a].phase == "recording", timeout=5000)
    stop.trigger()
    assert w.stopped and not w.killed
    w.succeed()
    wait_state(qtbot, env, a, D)
