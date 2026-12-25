"""M3.6: the History tab on M2.3's History service (shell calls faked)."""

import time
from datetime import datetime

import pytest
from PySide6.QtGui import QGuiApplication

from getthatvid.core.jobspec import JobSpec
from getthatvid.services.history import History
from getthatvid.services.store import Store
from getthatvid.ui import history_view
from getthatvid.ui.history_view import (
    COL_ACTIONS,
    COL_SAVED,
    COL_TITLE,
    OPEN,
    REDOWNLOAD,
    REMOVE,
    SHOW,
    HistoryController,
    HistoryModel,
    HistoryView,
    RemoveDialog,
    attach_history,
    saved_label,
    subtitle,
)
from getthatvid.ui.main_window import MainWindow


def spec(n: int, title: str = "", **kw) -> JobSpec:
    return JobSpec(video_id=f"vid{n:08d}", title=title or f"Video {n}", **kw)


# --- labels -------------------------------------------------------------------------------


def test_saved_label():
    now = datetime(2026, 12, 7, 15, 0).timestamp()
    at = lambda *a: datetime(*a).timestamp()  # noqa: E731
    assert saved_label(at(2026, 12, 7, 9, 5), now) == "Today 09:05"
    assert saved_label(at(2026, 12, 6, 23, 59), now) == "Yesterday 23:59"
    assert saved_label(at(2026, 12, 3, 8, 0), now) == "Thu 08:00"
    assert saved_label(at(2026, 6, 1, 8, 0), now) == "1 Jun"
    assert saved_label(at(2025, 12, 3, 8, 0), now) == "3 Dec 2025"


# --- fixtures -----------------------------------------------------------------------------


class Env:
    pass


@pytest.fixture
def env(qtbot, tmp_path):
    store = Store(tmp_path / "db.sqlite")
    e = Env()
    e.opened, e.revealed, e.recycled, e.queued, e.messages = [], [], [], [], []
    e.answer = (True, False)
    e.asked = []

    def recycle(path):
        e.recycled.append(path)
        path.unlink()

    history = History(store, opener=e.opened.append, revealer=e.revealed.append,
                      recycler=recycle)  # fmt: skip
    e.files = []
    base = time.time() - 3600
    for n in range(1, 4):
        f = tmp_path / f"Video {n}.mp4"
        f.write_bytes(b"x" * 2048 * n)
        e.files.append(f)
        store.add_history(spec(n), [str(f)], channel="Chan A" if n < 3 else "Other",
                          size=2048 * n, finished_at=base + n)  # fmt: skip
    model = HistoryModel(store)
    model.reload()
    view = HistoryView(model)
    qtbot.addWidget(view)
    view.resize(900, 400)

    def ask(_parent, n):
        e.asked.append(n)
        return e.answer

    e.ctl = HistoryController(view, history, enqueue=e.queued.append, ask_remove=ask,
                              status=e.messages.append)  # fmt: skip
    e.store, e.history, e.model, e.view, e.tmp = store, history, model, view, tmp_path
    yield e
    store.close()


def titles(env):
    return [r.entry.title for r in env.model.rows]


# --- model and view -----------------------------------------------------------------------


def test_lists_newest_first_with_channel_size_and_date(env):
    assert titles(env) == ["Video 3", "Video 2", "Video 1"]
    row = env.model.rows[0]
    assert subtitle(row) == "Other · 6.0 KB"
    assert env.model.index(0, COL_TITLE).data() == "Video 3"
    assert env.model.index(0, COL_SAVED).data().startswith(("Today", "Yesterday"))
    assert str(env.files[2]) in env.model.index(0, COL_TITLE).data(3)  # tooltip: path
    assert env.view.count_label.text() == "3 downloads"
    assert env.view._stack.currentWidget() is env.view.table


def test_empty_history(qtbot, tmp_path):
    store = Store(tmp_path / "e.sqlite")
    model = HistoryModel(store)
    model.reload()
    view = HistoryView(model)
    qtbot.addWidget(view)
    assert view._stack.currentIndex() == 0 and not view.search.isVisibleTo(view)
    store.close()


def test_search_filters_with_a_short_delay(qtbot, env):
    env.view.search.setText("other")
    assert titles(env) == ["Video 3", "Video 2", "Video 1"]  # not yet
    qtbot.waitUntil(lambda: titles(env) == ["Video 3"], timeout=2000)
    env.view.search.setText("vid00000001")
    env.view.apply_search()
    assert titles(env) == ["Video 1"]
    env.view.search.setText("nothing like it")
    env.view.apply_search()
    assert env.view._stack.currentWidget() is env.view.no_match
    assert env.view.search.isVisibleTo(env.view)  # so the search can be changed
    env.view.search.clear()
    env.view.apply_search()
    assert len(titles(env)) == 3


def test_pages_load_as_you_scroll(qtbot, tmp_path):
    store = Store(tmp_path / "p.sqlite")
    for n in range(7):
        store.add_history(spec(n), [], finished_at=1000 + n)
    model = HistoryModel(store, page_size=3)
    model.reload()
    assert model.rowCount() == 3 and model.canFetchMore()
    model.fetchMore()
    model.fetchMore()
    assert model.rowCount() == 7 and not model.canFetchMore()
    assert [r.entry.title for r in model.rows] == [f"Video {n}" for n in range(6, -1, -1)]
    store.close()


def test_new_entries_appear_at_the_top_if_they_match(env):
    f = env.tmp / "new.mp4"
    f.write_bytes(b"x")
    eid = env.store.add_history(spec(9, "Fresh one"), [str(f)])
    env.ctl.on_event(1, "history", {"entry_id": eid})
    assert titles(env)[0] == "Fresh one"
    env.ctl.on_event(1, "history", {"entry_id": eid})  # twice: still once
    assert titles(env).count("Fresh one") == 1
    env.ctl.on_event(1, "state", {"state": "done"})  # other events: ignored
    env.view.search.setText("chan a")
    env.view.apply_search()
    other = env.store.add_history(spec(10, "Not a match"), [], channel="Zed")
    env.ctl.on_event(2, "history", {"entry_id": other})
    assert "Not a match" not in titles(env)


def test_missing_files_are_marked_and_offer_download_again(env):
    env.files[0].unlink()  # Video 1
    env.model.reload()
    row = env.model.rows[2]
    assert row.missing and subtitle(row) == "Chan A · File moved or deleted"
    assert history_view.row_buttons(row) == [REDOWNLOAD, REMOVE]
    assert history_view.row_buttons(env.model.rows[0]) == [OPEN, SHOW]


# --- actions --------------------------------------------------------------------------------


def test_open_and_show_in_folder(env):
    first = env.model.rows[0].id
    env.ctl.run(OPEN, [first])
    env.ctl.run(SHOW, [first])
    assert env.opened == [env.files[2]] and env.revealed == [env.files[2]]
    env.view.table.doubleClicked.emit(env.model.index(0, COL_TITLE))
    assert env.opened == [env.files[2]] * 2
    env.view.table.doubleClicked.emit(env.model.index(0, COL_ACTIONS))  # the buttons: no
    assert len(env.opened) == 2


def test_open_a_moved_file_explains_and_marks_the_row(env):
    first = env.model.rows[0].id
    env.files[2].unlink()
    env.ctl.run(OPEN, [first])
    assert env.opened == [] and "isn't in its folder any more" in env.messages[-1]
    assert env.model.rows[0].missing
    env.ctl.run(SHOW, [first])  # opens the folder it was in
    assert env.opened == [env.tmp]


def test_download_again_queues_the_same_options(env):
    first, second = env.model.rows[0].id, env.model.rows[1].id
    env.ctl.run(REDOWNLOAD, [first])
    assert [s.video_id for s in env.queued] == ["vid00000003"]
    assert env.messages[-1] == "Added “Video 3” to the queue"
    env.ctl.run(REDOWNLOAD, [first, second])
    assert env.messages[-1] == "Added 2 videos to the queue"


def test_remove_keeps_files_unless_asked(env):
    first = env.model.rows[0].id
    env.answer = (False, True)
    env.ctl.run(REMOVE, [first])
    assert len(env.model.rows) == 3  # cancelled
    env.answer = (True, False)
    env.ctl.run(REMOVE, [first])
    assert titles(env) == ["Video 2", "Video 1"] and env.files[2].exists()
    assert len(env.store.history()) == 2
    assert env.messages[-1] == "Removed 1 download from the history"
    env.answer = (True, True)
    env.ctl.run(REMOVE, [r.id for r in env.model.rows])
    assert env.recycled == [env.files[1], env.files[0]] and titles(env) == []
    assert env.asked == [1, 1, 2]
    assert env.view._stack.currentIndex() == 0


def test_files_that_cant_be_recycled_keep_their_entry(env):
    def refuse(path):
        from getthatvid.services.history import HistoryError

        raise HistoryError(f"{path.name} is open in another app")

    env.history._recycle = refuse
    env.answer = (True, True)
    env.ctl.run(REMOVE, [env.model.rows[0].id])
    assert len(env.model.rows) == 3
    assert "kept in the history" in env.messages[-1] and "open in another app" in env.messages[-1]


def test_context_menu(env):
    ids = [env.model.rows[0].id]
    menu = env.ctl.build_menu(ids)
    enabled = {a.text(): a.isEnabled() for a in menu.actions() if a.text()}
    assert enabled == {"Open": True, "Show in folder": True, "Download again": True,
                       "Copy link": True, "Remove from history…": True}  # fmt: skip
    both = env.ctl.build_menu([r.id for r in env.model.rows[:2]])
    enabled = {a.text(): a.isEnabled() for a in both.actions() if a.text()}
    assert not enabled["Open"] and enabled["Copy links"]
    next(a for a in both.actions() if a.text() == "Copy links").trigger()
    assert QGuiApplication.clipboard().text().splitlines() == [
        "https://www.youtube.com/watch?v=vid00000003",
        "https://www.youtube.com/watch?v=vid00000002",
    ]
    next(a for a in menu.actions() if a.text() == "Download again").trigger()
    assert [s.video_id for s in env.queued] == ["vid00000003"]


def test_remove_dialog_explains_the_recycle_bin(qtbot):
    dlg = RemoveDialog(2)
    qtbot.addWidget(dlg)
    assert "these 2 downloads" in dlg.text.text() and "stay where they are" in dlg.text.text()
    assert not dlg.files_check.isChecked()
    dlg.files_check.setChecked(True)
    assert "Recycle Bin" in dlg.text.text()


def test_attach_history_and_del(qtbot, env):
    window = MainWindow()
    qtbot.addWidget(window)
    ctl = attach_history(window, env.model, env.history, ask_remove=lambda *_: (True, False))
    assert window.jobs_tabs.widget(1) is ctl.view and window.jobs_tabs.tabText(1) == "History"
    assert window.jobs_tabs.currentIndex() == 0
    ctl.view.table.selectionModel().select(
        env.model.index(0, 0),
        ctl.view.table.selectionModel().SelectionFlag.ClearAndSelect
        | ctl.view.table.selectionModel().SelectionFlag.Rows,
    )
    window.remove_requested.emit()  # on the Queue tab: not the history's
    assert len(env.model.rows) == 3
    window.jobs_tabs.setCurrentIndex(1)
    window.remove_requested.emit()
    assert titles(env) == ["Video 2", "Video 1"]
    assert window.statusBar().currentMessage() == "Removed 1 download from the history"
