"""The History tab (sweep_01.md M3.6, on M2.3's ``History`` service).

* ``HistoryModel``: finished downloads, newest first, loaded 200 at a time as
  you scroll, filtered by a search (title, channel or video ID). New entries
  appear at the top as downloads finish (the scheduler's "history" event).
* ``HistoryView``: a search box over the table, with an empty state.
* ``HistoryController``: Open, Show in folder, Download again and Remove from
  history (optionally moving the files to the Recycle Bin), from the row
  buttons, the right-click menu, double-click and Del.

A file that was moved or deleted since it was saved is marked on its row,
which then offers Download again instead of Open.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from getthatvid.core.jobspec import JobSpec
from getthatvid.core.times import format_size
from getthatvid.services.history import History, HistoryError
from getthatvid.services.store import HistoryEntry, Store
from getthatvid.ui.queue_view import ROW_HEIGHT, ActionsDelegate, QueueTable, TitleDelegate

log = logging.getLogger(__name__)

COL_TITLE, COL_SAVED, COL_ACTIONS = 0, 1, 2
HEADERS = ("Video", "Saved", "")
ROW_ROLE = Qt.ItemDataRole.UserRole
PAGE_SIZE = 200
SEARCH_DELAY_MS = 200

OPEN, SHOW, REDOWNLOAD, REMOVE = "open", "show", "redownload", "remove"
LABEL = {
    OPEN: "Open",
    SHOW: "Show in folder",
    REDOWNLOAD: "Download again",
    REMOVE: "Remove",
}


@dataclass(frozen=True)
class HistoryRow:
    entry: HistoryEntry
    missing: bool  # the video or audio file isn't where it was saved

    @property
    def id(self) -> int:
        return self.entry.id

    @classmethod
    def of(cls, entry: HistoryEntry) -> HistoryRow:
        return cls(entry, History.main_file(entry) is None)


# --- what a row says ----------------------------------------------------------------------


def saved_label(ts: float, now: float | None = None) -> str:
    """ "Today 14:05", "Yesterday 09:12", "Mon 14:05" (this week), "3 Dec" (this
    year) or "3 Dec 2025"."""
    when = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(time.time() if now is None else now).date()
    days = (today - when.date()).days
    clock = when.strftime("%H:%M")
    if days == 0:
        return f"Today {clock}"
    if days == 1:
        return f"Yesterday {clock}"
    if 1 < days < 7:
        return f"{when:%a} {clock}"
    if when.year == today.year:
        return f"{when.day} {when:%b}"
    return f"{when.day} {when:%b %Y}"


def subtitle(row: HistoryRow) -> str:
    parts = [row.entry.channel] if row.entry.channel else []
    if row.missing:
        parts.append("File moved or deleted")
    elif row.entry.size:
        parts.append(format_size(row.entry.size))
    return " · ".join(parts)


def row_buttons(row: HistoryRow) -> list[str]:
    return [REDOWNLOAD, REMOVE] if row.missing else [OPEN, SHOW]


def matches(entry: HistoryEntry, search: str) -> bool:
    """The same test as ``Store.history(search=...)`` (SQL LIKE, any case)."""
    s = search.strip().casefold()
    if not s:
        return True
    return any(s in (v or "").casefold() for v in (entry.title, entry.channel, entry.video_id))


# --- model --------------------------------------------------------------------------------


class HistoryModel(QAbstractTableModel):
    loaded = Signal()  # after a reload (for the empty state and count)

    def __init__(
        self, store: Store, parent: QObject | None = None, *, page_size: int = PAGE_SIZE
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.page_size = page_size
        self.rows: list[HistoryRow] = []
        self.search = ""
        self._more = False

    def reload(self) -> None:
        self.beginResetModel()
        self.rows = []
        self._more = True
        self._load_page()
        self.endResetModel()
        self.loaded.emit()

    def set_search(self, text: str) -> None:
        if text.strip() != self.search.strip():
            self.search = text
            self.reload()

    def _load_page(self) -> list[HistoryRow]:
        page = self.store.history(search=self.search, limit=self.page_size, offset=len(self.rows))
        self._more = len(page) == self.page_size
        new = [HistoryRow.of(e) for e in page]
        self.rows.extend(new)
        return new

    def canFetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> bool:  # noqa: B008
        return not parent.isValid() and self._more

    def fetchMore(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> None:  # noqa: B008
        if parent.isValid() or not self._more:
            return
        page = self.store.history(search=self.search, limit=self.page_size, offset=len(self.rows))
        self._more = len(page) == self.page_size
        known = {r.id for r in self.rows}
        new = [HistoryRow.of(e) for e in page if e.id not in known]
        if new:
            first = len(self.rows)
            self.beginInsertRows(QModelIndex(), first, first + len(new) - 1)
            self.rows.extend(new)
            self.endInsertRows()

    def add_entry(self, entry_id: int) -> bool:
        """A download just finished: put it at the top if it fits the search."""
        if any(r.id == entry_id for r in self.rows):
            return False
        entry = self.store.get_history(entry_id)
        if entry is None or not matches(entry, self.search):
            return False
        self.beginInsertRows(QModelIndex(), 0, 0)
        self.rows.insert(0, HistoryRow.of(entry))
        self.endInsertRows()
        return True

    def drop_ids(self, ids: Sequence[int]) -> None:
        gone = set(ids)
        for i in reversed(range(len(self.rows))):
            if self.rows[i].id in gone:
                self.beginRemoveRows(QModelIndex(), i, i)
                del self.rows[i]
                self.endRemoveRows()

    def recheck(self, entry_id: int) -> None:
        """Look again whether an entry's files are still there."""
        for i, r in enumerate(self.rows):
            if r.id == entry_id:
                self.rows[i] = HistoryRow.of(r.entry)
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(HEADERS) - 1))

    def get(self, entry_id: int) -> HistoryRow | None:
        return next((r for r in self.rows if r.id == entry_id), None)

    # --- table ---------------------------------------------------------------------------

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = 0) -> Any:
        if orientation is Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex | QPersistentModelIndex, role: int = 0) -> Any:
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = index.column()
        if role == ROW_ROLE:
            return row
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_TITLE:
                return row.entry.title
            if col == COL_SAVED:
                return saved_label(row.entry.finished_at)
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_TITLE:
                files = "\n".join(row.entry.files)
                return f"{row.entry.title}\n{files}" if files else row.entry.title
            if col == COL_SAVED:
                return datetime.fromtimestamp(row.entry.finished_at).strftime("%d %B %Y, %H:%M")
        if role == Qt.ItemDataRole.AccessibleTextRole and col == COL_TITLE:
            return f"{row.entry.title}, {subtitle(row)}, saved {saved_label(row.entry.finished_at)}"
        return None


def _row(index: QModelIndex | QPersistentModelIndex) -> HistoryRow:
    return index.data(ROW_ROLE)


def _buttons(index: QModelIndex | QPersistentModelIndex) -> tuple[int, list[tuple[str, str]]]:
    row = _row(index)
    return row.id, [(k, LABEL[k]) for k in row_buttons(row)]


# --- view ---------------------------------------------------------------------------------


class HistoryView(QWidget):
    def __init__(self, model: HistoryModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("historyView")
        self.model = model
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setObjectName("historySearch")
        self.search.setPlaceholderText("Search by title, channel or video ID")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Search history")
        self.count_label = QLabel()
        self.count_label.setProperty("muted", "true")
        bar.addWidget(self.search, 1)
        bar.addWidget(self.count_label)
        lay.addLayout(bar)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(SEARCH_DELAY_MS)
        self._timer.timeout.connect(self.apply_search)
        self.search.textChanged.connect(self._timer.start)

        from getthatvid.ui.main_window import empty_state  # avoid an import cycle

        self._stack = QStackedLayout()
        self._stack.addWidget(
            empty_state(
                "No downloads yet",
                "Finished downloads are listed here, so you can open or find them later.",
                "historyEmpty",
            )
        )
        self.no_match = empty_state("Nothing matches", "", "historyNoMatch")
        self._stack.addWidget(self.no_match)

        self.table = QueueTable(COL_ACTIONS)
        self.table.setObjectName("historyTable")
        self.table.setAccessibleName("Download history")
        self.table.setModel(model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setMouseTracking(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.title_delegate = TitleDelegate(lambda i: subtitle(_row(i)), self.table)
        self.actions_delegate = ActionsDelegate(_buttons, self.table)
        self.table.setItemDelegateForColumn(COL_TITLE, self.title_delegate)
        self.table.setItemDelegateForColumn(COL_ACTIONS, self.actions_delegate)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(COL_SAVED, QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(COL_ACTIONS, QHeaderView.ResizeMode.Fixed)
        head.resizeSection(COL_SAVED, 160)
        head.resizeSection(
            COL_ACTIONS,
            ActionsDelegate.width_for(
                self.fontMetrics(),
                [[LABEL[OPEN], LABEL[SHOW]], [LABEL[REDOWNLOAD], LABEL[REMOVE]]],
            ),
        )
        head.setHighlightSections(False)
        self._stack.addWidget(self.table)
        lay.addLayout(self._stack, 1)

        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            sig.connect(self._update)
        self._update()

    def apply_search(self) -> None:
        self._timer.stop()
        self.model.set_search(self.search.text())
        self._update()

    def _update(self, *_: object) -> None:
        n = self.model.rowCount()
        searching = bool(self.model.search.strip())
        if n:
            self._stack.setCurrentWidget(self.table)
        elif searching:
            title = self.no_match.findChild(QLabel, "emptyTitle")
            if title is not None:
                title.setText(f"Nothing matches “{self.model.search.strip()}”")
            self._stack.setCurrentWidget(self.no_match)
        else:
            self._stack.setCurrentIndex(0)
        self.search.setVisible(n > 0 or searching)
        more = "+" if self.model.canFetchMore() else ""
        if not n:
            self.count_label.setText("")
        else:
            self.count_label.setText(f"{n}{more} download{'s' if n != 1 or more else ''}")

    def selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self.model.rows[r].id for r in rows]


# --- removing -----------------------------------------------------------------------------


class RemoveDialog(QDialog):
    """ "Remove N from history?" with an unticked "also move the files to the
    Recycle Bin"."""

    def __init__(self, n: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Remove from history")
        lay = QVBoxLayout(self)
        what = "this download" if n == 1 else f"these {n} downloads"
        text = QLabel(f"Remove {what} from the history? The files stay where they are.")
        text.setWordWrap(True)
        self.files_check = QCheckBox("Also move the files to the Recycle Bin")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Remove")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.files_check.toggled.connect(self._files_toggled)
        self.text = text
        self._what = what
        lay.addWidget(text)
        lay.addWidget(self.files_check)
        lay.addWidget(buttons)

    def _files_toggled(self, on: bool) -> None:
        tail = (
            "Their files go to the Recycle Bin, so you can still get them back."
            if on
            else "The files stay where they are."
        )
        self.text.setText(f"Remove {self._what} from the history? {tail}")


def _ask_remove(parent: QWidget, n: int) -> tuple[bool, bool]:
    dlg = RemoveDialog(n, parent)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    return ok, dlg.files_check.isChecked()


# --- controller ---------------------------------------------------------------------------


class HistoryController(QObject):
    def __init__(
        self,
        view: HistoryView,
        history: History,
        *,
        enqueue: Callable[[JobSpec], Any] | None = None,
        ask_remove: Callable[[QWidget, int], tuple[bool, bool]] = _ask_remove,
        status: Callable[[str], None] = lambda _msg: None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or view)
        self.view = view
        self.model = view.model
        self.history = history
        self.enqueue = enqueue
        self.ask_remove = ask_remove
        self.status = status
        view.actions_delegate.clicked.connect(self._row_action)
        view.table.customContextMenuRequested.connect(self._menu)
        view.table.doubleClicked.connect(self._double_clicked)

    def on_event(self, _job_id: int, kind: str, data: dict[str, Any]) -> None:
        """The scheduler's listener events: a finished download's new entry."""
        if kind == "history" and data.get("entry_id") is not None:
            self.model.add_entry(int(data["entry_id"]))

    # --- actions -------------------------------------------------------------------------

    def run(self, action: str, ids: Sequence[int]) -> None:
        ids = [i for i in ids if self.model.get(i) is not None]
        if not ids:
            return
        if action == REMOVE:
            self.remove(ids)
        elif action == REDOWNLOAD:
            self.redownload(ids)
        elif action in (OPEN, SHOW):
            self._file_action(action, ids[0])

    def _file_action(self, action: str, entry_id: int) -> None:
        try:
            if action == OPEN:
                self.history.open_file(entry_id)
            else:
                self.history.show_in_folder(entry_id)
        except (HistoryError, OSError) as exc:
            self.status(str(exc))
        self.model.recheck(entry_id)

    def redownload(self, ids: Sequence[int]) -> None:
        if self.enqueue is None:
            return
        specs = [self.history.redownload_spec(i) for i in ids]
        for spec in specs:
            self.enqueue(spec)
        if len(specs) == 1:
            self.status(f"Added “{specs[0].title}” to the queue")
        else:
            self.status(f"Added {len(specs)} videos to the queue")

    def remove(self, ids: Sequence[int]) -> None:
        ok, delete_files = self.ask_remove(self.view, len(ids))
        if not ok:
            return
        result = self.history.delete(ids, delete_files=delete_files)
        self.model.drop_ids(result.deleted)
        self.view._update()
        if result.kept:
            n = len(result.kept)
            first = next(iter(result.kept.values()))
            self.status(
                f"{n} download{'s were' if n != 1 else ' was'} kept in the history: {first}"
            )
        elif result.deleted:
            n = len(result.deleted)
            self.status(f"Removed {n} download{'s' if n != 1 else ''} from the history")

    def remove_selected(self) -> None:
        self.run(REMOVE, self.view.selected_ids())

    def copy_links(self, ids: Sequence[int]) -> None:
        urls = []
        for i in ids:
            row = self.model.get(i)
            if row is not None:
                spec = row.entry.spec
                urls.append(
                    spec.url if spec else f"https://www.youtube.com/watch?v={row.entry.video_id}"
                )
        QGuiApplication.clipboard().setText("\n".join(urls))

    def _row_action(self, entry_id: int, action: str) -> None:
        self.run(action, [entry_id])

    def _double_clicked(self, index: QModelIndex) -> None:
        if index.column() == COL_ACTIONS:
            return
        row = self.model.rows[index.row()]
        if not row.missing:
            self._file_action(OPEN, row.id)

    # --- menu ----------------------------------------------------------------------------

    def build_menu(self, ids: Sequence[int]) -> QMenu:
        rows = [r for i in ids if (r := self.model.get(i)) is not None]
        menu = QMenu(self.view)
        menu.setObjectName("historyMenu")

        def add(text: str, enabled: bool, slot: Callable[[], None]) -> QAction:
            act = menu.addAction(text)
            act.setEnabled(enabled)
            act.triggered.connect(slot)
            return act

        one = rows[0] if len(rows) == 1 else None
        add(LABEL[OPEN], one is not None and not one.missing, partial(self.run, OPEN, ids))
        add(LABEL[SHOW], one is not None, partial(self.run, SHOW, ids))
        add(LABEL[REDOWNLOAD], bool(rows) and self.enqueue is not None,
            partial(self.run, REDOWNLOAD, ids))  # fmt: skip
        add("Copy link" if len(rows) == 1 else "Copy links", bool(rows),
            partial(self.copy_links, ids))  # fmt: skip
        menu.addSeparator()
        add("Remove from history…", bool(rows), partial(self.run, REMOVE, ids))
        return menu

    def _menu(self, pos: QPoint) -> None:
        table = self.view.table
        index = table.indexAt(pos)
        if not index.isValid():
            return
        if not table.selectionModel().isRowSelected(index.row(), QModelIndex()):
            table.selectRow(index.row())
        menu = self.build_menu(self.view.selected_ids())
        menu.exec(table.viewport().mapToGlobal(pos))
        menu.deleteLater()


def attach_history(
    window: Any, model: HistoryModel, history: History, **kw: Any
) -> HistoryController:
    """Put the history in the window's History tab, with Del and the status bar."""
    view = HistoryView(model)
    window.set_history_widget(view)
    kw.setdefault("status", lambda msg: window.statusBar().showMessage(msg, 5000))
    ctl = HistoryController(view, history, parent=window, **kw)

    def remove() -> None:
        if window.jobs_tabs.currentWidget() is view and not view.search.hasFocus():
            ctl.remove_selected()

    window.remove_requested.connect(remove)
    return ctl


__all__ = [
    "HistoryController",
    "HistoryModel",
    "HistoryRow",
    "HistoryView",
    "RemoveDialog",
    "attach_history",
    "matches",
    "saved_label",
    "subtitle",
]
