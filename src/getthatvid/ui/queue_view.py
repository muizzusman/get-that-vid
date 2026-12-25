"""The Queue tab (sweep_01.md M3.5; fixes F06).

* ``QueueView``: a toolbar (overall progress, Pause all / Resume all, Clear
  finished) over a table of jobs. Multi-select, drag rows to reorder, and a
  right-click menu. Shows an empty state when the queue is empty.
* ``StatusDelegate`` draws each job's status line and a thin progress bar;
  ``ActionsDelegate`` draws the row's buttons (Pause/Cancel, Resume, Retry,
  Remove, Open, Show in folder) and reports clicks.
* ``QueueController`` turns clicks, the menu, Del/Space and drags into
  scheduler calls, and keeps the status bar and taskbar progress current.

"Clear finished" removes done, failed **and** cancelled jobs (F06).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QRectF,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
)
from PySide6.QtGui import QAction, QFontMetrics, QGuiApplication, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedLayout,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from getthatvid.services.store import FINISHED, JobState
from getthatvid.ui.queue_model import (
    ACTION_LABEL,
    COL_ACTIONS,
    COL_STATUS,
    COL_TITLE,
    ROW_ROLE,
    Action,
    Overall,
    QueueModel,
    QueueRow,
    actions_for,
    choice_label,
    job_fraction,
    overall,
    row_actions,
    status_text,
)
from getthatvid.ui.taskbar import TaskbarProgress, TaskbarState

log = logging.getLogger(__name__)

ROW_HEIGHT = 46
BUTTON_H = 24
BUTTON_PAD = 10
BUTTON_GAP = 6


# --------------------------------------------------------------------------------------
#  Delegates
# --------------------------------------------------------------------------------------


def _row(index: QModelIndex | QPersistentModelIndex) -> QueueRow:
    return index.data(ROW_ROLE)


class TitleDelegate(QStyledItemDelegate):
    """The display text, with a second, muted line from *subtitle_of* (by
    default the queue's choice: "720p · Playlist name")."""

    def __init__(
        self,
        subtitle_of: Callable[[QModelIndex | QPersistentModelIndex], str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.subtitle_of = subtitle_of or (lambda index: choice_label(_row(index).spec))

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        style = opt.widget.style() if opt.widget else QGuiApplication.style()  # type: ignore[union-attr]
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        r = opt.rect.adjusted(8, 4, -8, -4)
        fm = QFontMetrics(opt.font)
        pal = opt.palette
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        painter.save()
        painter.setPen(pal.color(QPalette.ColorRole.Text))
        top = QRect(r.left(), r.top(), r.width(), r.height() // 2)
        painter.drawText(top, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(text, Qt.TextElideMode.ElideRight, r.width()))  # fmt: skip
        muted = pal.color(QPalette.ColorRole.PlaceholderText)
        painter.setPen(pal.color(QPalette.ColorRole.Text) if selected else muted)
        bottom = QRect(r.left(), r.top() + r.height() // 2, r.width(), r.height() // 2)
        painter.drawText(
            bottom,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm.elidedText(self.subtitle_of(index), Qt.TextElideMode.ElideRight, r.width()),
        )
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(200, ROW_HEIGHT)


class StatusDelegate(QStyledItemDelegate):
    """The status line, and a progress bar for unfinished jobs."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QGuiApplication.style()  # type: ignore[union-attr]
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        row = _row(index)
        pal = opt.palette
        r = opt.rect.adjusted(8, 6, -8, -6)
        fm = QFontMetrics(opt.font)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = pal.color(QPalette.ColorRole.Text)
        if row.state is JobState.FAILED:
            color = pal.color(QPalette.ColorRole.BrightText)  # the theme's danger colour
        elif row.state in (JobState.CANCELLED, JobState.QUEUED, JobState.PAUSED):
            color = pal.color(QPalette.ColorRole.PlaceholderText)
        painter.setPen(color)
        show_bar = row.state in (JobState.RUNNING, JobState.PAUSED)
        text_rect = QRect(r.left(), r.top(), r.width(), r.height() - (8 if show_bar else 0))
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            fm.elidedText(status_text(row), Qt.TextElideMode.ElideRight, r.width()),
        )
        if show_bar:
            track = QRectF(r.left(), r.bottom() - 5, r.width(), 5)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pal.color(QPalette.ColorRole.Midlight))
            painter.drawRoundedRect(track, 2.5, 2.5)
            frac = job_fraction(row)
            if frac > 0:
                fill = QRectF(track.left(), track.top(), max(5.0, track.width() * frac), 5)
                # The app palette: the table's stylesheet turns its own Highlight
                # into the pale selection colour.
                bar = QGuiApplication.palette().color(QPalette.ColorRole.Highlight)
                if row.state is JobState.PAUSED:
                    bar = pal.color(QPalette.ColorRole.PlaceholderText)
                painter.setBrush(bar)
                painter.drawRoundedRect(fill, 2.5, 2.5)
        painter.restore()


Buttons = tuple[int, Sequence[tuple[str, str]]]  # (row id, [(key, label), ...])


def queue_buttons(index: QModelIndex | QPersistentModelIndex) -> Buttons:
    row = _row(index)
    return row.id, [(a.value, ACTION_LABEL[a]) for a in row_actions(row.state, row.phase)]


class ActionsDelegate(QStyledItemDelegate):
    """Draws a row's buttons and emits ``clicked(row_id, key)``. *buttons_of*
    says which buttons an index has (the Queue and History tabs share this)."""

    clicked = Signal(int, str)

    def __init__(
        self,
        buttons_of: Callable[[QModelIndex | QPersistentModelIndex], Buttons] = queue_buttons,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.buttons_of = buttons_of
        self.hover: tuple[int, str] | None = None
        self.pressed: tuple[int, str] | None = None

    def buttons(
        self, option_rect: QRect, font_metrics: QFontMetrics, labels: Sequence[tuple[str, str]]
    ) -> list[tuple[str, QRect]]:
        widths = [font_metrics.horizontalAdvance(text) + 2 * BUTTON_PAD for _, text in labels]
        total = sum(widths) + BUTTON_GAP * (len(widths) - 1)
        x = option_rect.right() - 8 - total
        y = option_rect.center().y() - BUTTON_H // 2
        out = []
        for (key, _), w in zip(labels, widths, strict=True):
            out.append((key, QRect(x, y, w, BUTTON_H)))
            x += w + BUTTON_GAP
        return out

    @staticmethod
    def width_for(font_metrics: QFontMetrics, label_sets: Iterable[Sequence[str]] = ()) -> int:
        """Wide enough for the widest set of buttons (default: the queue's)."""
        sets = list(label_sets) or [
            *([ACTION_LABEL[a] for a in row_actions(state)] for state in JobState),
            [ACTION_LABEL[a] for a in row_actions(JobState.RUNNING, "recording")],
        ]
        widest = 0
        for labels in sets:
            w = sum(font_metrics.horizontalAdvance(t) + 2 * BUTTON_PAD for t in labels)
            widest = max(widest, w + BUTTON_GAP * (len(labels) - 1))
        return widest + 16

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QGuiApplication.style()  # type: ignore[union-attr]
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        row_id, labels = self.buttons_of(index)
        text_of = dict(labels)
        pal = opt.palette
        fm = QFontMetrics(opt.font)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for action, rect in self.buttons(opt.rect, fm, labels):
            key = (row_id, action)
            bg = pal.color(QPalette.ColorRole.Base)
            if key == self.pressed:
                bg = pal.color(QPalette.ColorRole.Mid)
            elif key == self.hover:
                bg = pal.color(QPalette.ColorRole.Midlight)
            border = pal.color(QPalette.ColorRole.Mid)
            if key == self.hover:
                border = pal.color(QPalette.ColorRole.Highlight)
            painter.setPen(border)
            painter.setBrush(bg)
            painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 5, 5)
            painter.setPen(pal.color(QPalette.ColorRole.ButtonText))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text_of[action])
        painter.restore()

    def hit(self, option: QStyleOptionViewItem, index: QModelIndex,
            pos: QPoint) -> str | None:  # fmt: skip
        fm = QFontMetrics(option.font)
        for action, rect in self.buttons(option.rect, fm, self.buttons_of(index)[1]):
            if rect.contains(pos):
                return action
        return None

    def editorEvent(
        self, event: QEvent, model: Any, option: QStyleOptionViewItem, index: QModelIndex
    ) -> bool:
        t = event.type()
        if t not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                     QEvent.Type.MouseMove, QEvent.Type.MouseButtonDblClick):  # fmt: skip
            return False
        pos = event.position().toPoint()  # type: ignore[attr-defined]
        action = self.hit(option, index, pos)
        row_id = self.buttons_of(index)[0]
        key = (row_id, action) if action is not None else None
        if t == QEvent.Type.MouseMove:
            if key != self.hover:
                self.hover = key
                self._repaint(option)
            return False
        if event.button() != Qt.MouseButton.LeftButton:  # type: ignore[attr-defined]
            return False
        if t in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.pressed = key
            self._repaint(option)
            return key is not None  # don't change the selection when pressing a button
        pressed, self.pressed = self.pressed, None
        self._repaint(option)
        if key is not None and key == pressed:
            self.clicked.emit(row_id, action)
            return True
        return False

    def _repaint(self, option: QStyleOptionViewItem) -> None:
        widget = option.widget
        if widget is not None:
            widget.update()  # type: ignore[union-attr]


# --------------------------------------------------------------------------------------
#  View
# --------------------------------------------------------------------------------------


class QueueTable(QTableView):
    """A table whose button column stops showing hover when the mouse leaves."""

    def __init__(self, actions_column: int = COL_ACTIONS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.actions_column = actions_column

    def leaveEvent(self, event: QEvent) -> None:
        delegate = self.itemDelegateForColumn(self.actions_column)
        if isinstance(delegate, ActionsDelegate) and delegate.hover is not None:
            delegate.hover = None
            self.viewport().update()
        super().leaveEvent(event)


class QueueView(QWidget):
    def __init__(self, model: QueueModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("queueView")
        self.model = model
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setObjectName("queueSummary")
        self.summary.setProperty("muted", "true")
        self.pause_all_button = QPushButton("Pause all")
        self.resume_all_button = QPushButton("Resume all")
        self.clear_button = QPushButton("Clear finished")
        self.clear_button.setToolTip("Remove done, failed and cancelled downloads from the list")
        bar.addWidget(self.summary, 1)
        for b in (self.pause_all_button, self.resume_all_button, self.clear_button):
            bar.addWidget(b)
        lay.addLayout(bar)

        self._stack = QStackedLayout()
        from getthatvid.ui.main_window import empty_state  # avoid an import cycle

        self._stack.addWidget(
            empty_state(
                "Nothing in the queue",
                "Downloads you start appear here, with progress, pause and cancel.",
                "queueEmpty",
            )
        )
        self.table = QueueTable()
        self.table.setObjectName("queueTable")
        self.table.setAccessibleName("Download queue")
        self.table.setModel(model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.table.setDragEnabled(True)
        self.table.setAcceptDrops(True)
        self.table.setDropIndicatorShown(True)
        self.table.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.table.setDragDropOverwriteMode(False)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setMouseTracking(True)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self.title_delegate = TitleDelegate(parent=self.table)
        self.status_delegate = StatusDelegate(self.table)
        self.actions_delegate = ActionsDelegate(parent=self.table)
        self.table.setItemDelegateForColumn(COL_TITLE, self.title_delegate)
        self.table.setItemDelegateForColumn(COL_STATUS, self.status_delegate)
        self.table.setItemDelegateForColumn(COL_ACTIONS, self.actions_delegate)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(COL_ACTIONS, QHeaderView.ResizeMode.Fixed)
        head.resizeSection(COL_STATUS, 400)
        head.resizeSection(COL_ACTIONS, ActionsDelegate.width_for(self.fontMetrics()))
        head.setHighlightSections(False)
        self._stack.addWidget(self.table)
        lay.addLayout(self._stack, 1)

        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            sig.connect(self._update_empty)
        model.totals_changed.connect(self.show_totals)
        self._update_empty()
        self.show_totals(overall(model.rows))

    def _update_empty(self, *_: object) -> None:
        has_rows = self.model.rowCount() > 0
        self._stack.setCurrentIndex(1 if has_rows else 0)
        for b in (self.pause_all_button, self.resume_all_button, self.clear_button):
            b.setVisible(has_rows)

    def selected_ids(self) -> list[int]:
        rows = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self.model.rows[r].id for r in rows]

    def show_totals(self, totals: Overall | None) -> None:
        if totals is None or not self.model.rows:
            self.summary.setText("")
            self.pause_all_button.setEnabled(False)
            self.resume_all_button.setEnabled(False)
            self.clear_button.setEnabled(False)
            return
        parts = []
        if totals.running:
            parts.append(f"{totals.running} downloading")
        if totals.queued:
            parts.append(f"{totals.queued} waiting")
        if totals.paused:
            parts.append(f"{totals.paused} paused")
        if totals.failed:
            parts.append(f"{totals.failed} failed")
        if totals.fraction is not None:
            parts.append(f"{totals.fraction:.0%} overall")
        self.summary.setText(" · ".join(parts) or "All finished")
        self.pause_all_button.setEnabled(totals.active)
        self.resume_all_button.setEnabled(totals.paused > 0)
        self.clear_button.setEnabled(any(r.state in FINISHED for r in self.model.rows))


# --------------------------------------------------------------------------------------
#  Controller
# --------------------------------------------------------------------------------------


class SchedulerLike(Protocol):
    def pause(self, job_id: int) -> None: ...
    def stop_recording(self, job_id: int) -> bool: ...
    def resume(self, job_id: int) -> None: ...
    def retry(self, job_id: int) -> None: ...
    def cancel(self, job_id: int, *, delete_files: bool = False) -> None: ...
    def remove(self, job_ids: Sequence[int], *, delete_files: bool = False) -> None: ...
    def reorder(self, job_ids: Sequence[int]) -> None: ...
    def clear_finished(self) -> int: ...
    def pause_all(self) -> None: ...
    def resume_all(self) -> None: ...
    @property
    def held(self) -> bool: ...


class _Remove(QRunnable):
    """``Scheduler.remove`` waits for running downloads to stop: off the UI thread."""

    def __init__(self, ctl: QueueController, ids: list[int]) -> None:
        super().__init__()
        self._ctl, self._ids = ctl, ids

    def run(self) -> None:
        try:
            self._ctl.scheduler.remove(self._ids, delete_files=True)
        except Exception as exc:
            log.warning("Removing %s failed: %s", self._ids, exc)
        self._ctl._removed.emit(self._ids)


def _confirm_stop(parent: QWidget, n: int) -> bool:
    answer = QMessageBox.question(
        parent,
        "Stop downloads?",
        f"{n} of these download{'s are' if n != 1 else ' is'} not finished. "
        "Stop and remove them? What was downloaded so far is deleted.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


class QueueController(QObject):
    _removed = Signal(list)
    removed = Signal(list)  # for tests and the history view (M3.6)

    def __init__(
        self,
        view: QueueView,
        scheduler: SchedulerLike,
        *,
        opener: Callable[[Path], None] | None = None,
        revealer: Callable[[Path], None] | None = None,
        confirm_stop: Callable[[QWidget, int], bool] = _confirm_stop,
        status: Callable[[str], None] = lambda _msg: None,
        activity: Callable[[int, int], None] = lambda _r, _q: None,
        taskbar: TaskbarProgress | None = None,
        show_log: Callable[[int], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or view)
        self.show_log = show_log
        from getthatvid.services.history import open_with_default_app, reveal_in_explorer

        self.view = view
        self.model = view.model
        self.scheduler = scheduler
        self.opener = opener or open_with_default_app
        self.revealer = revealer or reveal_in_explorer
        self.confirm_stop = confirm_stop
        self.status = status
        self.activity = activity
        self.taskbar = taskbar
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._removing: set[int] = set()

        view.actions_delegate.clicked.connect(self._row_action)
        view.table.customContextMenuRequested.connect(self._menu)
        view.table.doubleClicked.connect(self._double_clicked)
        view.pause_all_button.clicked.connect(self.pause_all)
        view.resume_all_button.clicked.connect(self.resume_all)
        view.clear_button.clicked.connect(self.clear_finished)
        self.model.rows_reordered.connect(self._reordered)
        self.model.totals_changed.connect(self._totals)
        self._removed.connect(self._after_remove)

    # --- actions ---------------------------------------------------------------------------

    def run(self, action: Action, ids: Sequence[int]) -> None:
        rows = [r for i in ids if (r := self.model.get(i)) is not None]
        if action is Action.REMOVE:
            self.remove([r.id for r in rows])
            return
        for row in rows:
            try:
                self._one(action, row)
            except Exception as exc:  # e.g. it finished a moment ago
                log.info("%s on job %d: %s", action, row.id, exc)

    def _one(self, action: Action, row: QueueRow) -> None:
        s = row.state
        if action is Action.STOP and s is JobState.RUNNING:
            self.scheduler.stop_recording(row.id)
        elif action is Action.PAUSE and s in (JobState.QUEUED, JobState.RUNNING):
            self.scheduler.pause(row.id)
        elif action is Action.RESUME and s is JobState.PAUSED:
            self.scheduler.resume(row.id)
        elif action is Action.RETRY and s in (JobState.FAILED, JobState.CANCELLED):
            self.scheduler.retry(row.id)
        elif action is Action.CANCEL and s not in FINISHED:
            self.scheduler.cancel(row.id, delete_files=True)
        elif action in (Action.OPEN, Action.SHOW) and s is JobState.DONE:
            self._file_action(action, row)

    def _file_action(self, action: Action, row: QueueRow) -> None:
        files = [Path(f) for f in row.files[:1]]  # the video; subtitle files come after it
        existing = [f for f in files if f.exists()]
        if not existing:
            self.status("The file isn't there any more: it was moved or deleted.")
            return
        try:
            (self.opener if action is Action.OPEN else self.revealer)(existing[0])
        except OSError as exc:
            self.status(f"Couldn't open it: {exc}")

    def _row_action(self, job_id: int, action: str) -> None:
        self.run(Action(action), [job_id])

    def remove(self, ids: Sequence[int]) -> None:
        ids = [i for i in ids if i not in self._removing and self.model.get(i) is not None]
        if not ids:
            return
        unfinished = [i for i in ids if self.model.get(i).state not in FINISHED]  # type: ignore[union-attr]
        if unfinished and not self.confirm_stop(self.view, len(unfinished)):
            return
        self._removing.update(ids)
        self._pool.start(_Remove(self, list(ids)))

    def _after_remove(self, ids: list[int]) -> None:
        self._removing.difference_update(ids)
        self.model.drop_ids(ids)
        self.removed.emit(ids)

    def wait(self, ms: int = 10_000) -> bool:
        return self._pool.waitForDone(ms)

    def remove_selected(self) -> None:
        self.remove(self.view.selected_ids())

    def toggle_pause_selected(self) -> None:
        """Space: pause what's going, resume what's paused."""
        for jid in self.view.selected_ids():
            row = self.model.get(jid)
            if row is None:
                continue
            if row.state in (JobState.QUEUED, JobState.RUNNING):
                self.run(Action.PAUSE, [jid])
            elif row.state is JobState.PAUSED:
                self.run(Action.RESUME, [jid])

    def pause_all(self) -> None:
        self.scheduler.pause_all()
        self.status("Paused all downloads")

    def resume_all(self) -> None:
        self.scheduler.resume_all()
        self.view.resume_all_button.setEnabled(False)

    def clear_finished(self) -> None:
        n = self.scheduler.clear_finished()
        self.model.drop_finished()
        self.status(f"Cleared {n} finished download{'s' if n != 1 else ''}" if n else "")

    def move_to(self, ids: Sequence[int], top: bool) -> None:
        self.model.move_ids(ids, 0 if top else len(self.model.rows))

    def _reordered(self, ids: list[int]) -> None:
        self.scheduler.reorder(ids)

    def _double_clicked(self, index: QModelIndex) -> None:
        row = self.model.rows[index.row()]
        if row.state is JobState.DONE and index.column() != COL_ACTIONS:
            self._file_action(Action.OPEN, row)

    def copy_links(self, ids: Sequence[int]) -> None:
        urls = [r.spec.url for i in ids if (r := self.model.get(i)) is not None]
        QGuiApplication.clipboard().setText("\n".join(urls))

    # --- menu ------------------------------------------------------------------------------

    def build_menu(self, ids: Sequence[int]) -> QMenu:
        rows = [r for i in ids if (r := self.model.get(i)) is not None]
        possible = actions_for(rows)
        menu = QMenu(self.view)
        menu.setObjectName("queueMenu")

        def add(text: str, enabled: bool, slot: Callable[[], None]) -> QAction:
            act = menu.addAction(text)
            act.setEnabled(enabled)
            act.triggered.connect(slot)
            return act

        if Action.STOP in possible:
            add("Stop recording (keep it)", True, partial(self.run, Action.STOP, ids))
        for action in (Action.PAUSE, Action.RESUME, Action.RETRY, Action.CANCEL):
            # partial, not a default-arg lambda: triggered(bool) would fill the default
            add(ACTION_LABEL[action], action in possible, partial(self.run, action, ids))
        add("Remove from queue", bool(rows), lambda: self.remove(ids))
        menu.addSeparator()
        one_done = len(rows) == 1 and rows[0].state is JobState.DONE
        add("Open", one_done, lambda: self.run(Action.OPEN, ids))
        add("Show in folder", one_done, lambda: self.run(Action.SHOW, ids))
        add("Copy link" if len(rows) == 1 else "Copy links", bool(rows),
            lambda: self.copy_links(ids))  # fmt: skip
        if self.show_log is not None:
            show_log = self.show_log
            add("Show log", len(rows) == 1, lambda: show_log(rows[0].id))
        menu.addSeparator()
        add("Move to top", bool(rows), lambda: self.move_to(ids, top=True))
        add("Move to bottom", bool(rows), lambda: self.move_to(ids, top=False))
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

    # --- totals ----------------------------------------------------------------------------

    def _totals(self, totals: Overall) -> None:
        self.activity(totals.running, totals.queued + totals.paused)
        # After "Pause all" nothing new starts until "Resume all", paused rows or not.
        if self.model.rows:
            self.view.resume_all_button.setEnabled(totals.paused > 0 or self.scheduler.held)
        if self.taskbar is None:
            return
        if totals.fraction is None:
            self.taskbar.set(TaskbarState.NONE)
        elif totals.running == 0 and totals.paused and not totals.queued:
            self.taskbar.set(TaskbarState.PAUSED, totals.fraction)
        elif totals.failed:
            self.taskbar.set(TaskbarState.ERROR, totals.fraction)
        else:
            self.taskbar.set(TaskbarState.NORMAL, totals.fraction)


def attach_queue(
    window: Any, model: QueueModel, scheduler: SchedulerLike, **kw: Any
) -> QueueController:
    """Put the queue in the window's Queue tab and hook up Del, Space, the
    status bar and the taskbar button."""
    view = QueueView(model)
    window.set_queue_widget(view)
    ctl = QueueController(
        view,
        scheduler,
        status=lambda msg: window.statusBar().showMessage(msg, 5000),
        activity=window.set_activity,
        parent=window,
        **kw,
    )

    def on_queue_tab() -> bool:
        return window.jobs_tabs.currentWidget() is view

    def remove() -> None:
        if on_queue_tab():
            ctl.remove_selected()

    def toggle() -> None:
        if on_queue_tab():
            ctl.toggle_pause_selected()

    window.remove_requested.connect(remove)
    window.pause_toggle_requested.connect(toggle)
    ctl._totals(overall(model.rows))
    return ctl


__all__ = [
    "ActionsDelegate",
    "QueueController",
    "QueueView",
    "StatusDelegate",
    "TitleDelegate",
    "attach_queue",
]
