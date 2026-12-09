"""The queue as a Qt table model (sweep_01.md M3.5).

* ``QueueBridge`` takes the scheduler's listener calls, which arrive on its
  threads, and re-emits them on the UI thread.
* ``QueueModel`` holds one ``QueueRow`` per job, in queue order, and keeps it
  current from those events (state, progress). It supports multi-row drag to
  reorder; the controller tells the scheduler the new order.
* Plain functions decide what a row says and which buttons it has, so they're
  testable without a view: ``status_text``, ``row_actions``, ``job_fraction``
  and ``overall``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QByteArray,
    QMimeData,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    Signal,
)

from getthatvid.core.errors import ErrorInfo
from getthatvid.core.jobspec import AudioOutput, DownloadMode, JobSpec
from getthatvid.core.times import (
    format_duration,
    format_eta,
    format_size,
    format_speed,
    format_time,
)
from getthatvid.services.store import FINISHED, JobRecord, JobState, Store

COL_TITLE, COL_STATUS, COL_ACTIONS = 0, 1, 2
HEADERS = ("Video", "Status", "")
ROW_ROLE = Qt.ItemDataRole.UserRole
MIME = "application/x-getthatvid-job-ids"

PHASE_LABEL = {
    "probing": "Starting",
    "waiting": "Waiting for the stream to start",
    "recording": "Recording",
    "downloading_video": "Downloading video",
    "downloading_audio": "Downloading audio",
    "merging": "Merging",
    "converting": "Converting",
    "embedding": "Adding extras",
    "done": "Finishing",
}


class Action(StrEnum):
    PAUSE = "pause"
    STOP = "stop"  # end a live recording and keep it (M4.4)
    RESUME = "resume"
    CANCEL = "cancel"
    RETRY = "retry"
    REMOVE = "remove"
    OPEN = "open"
    SHOW = "show"


ACTION_LABEL = {
    Action.PAUSE: "Pause",
    Action.STOP: "Stop",
    Action.RESUME: "Resume",
    Action.CANCEL: "Cancel",
    Action.RETRY: "Retry",
    Action.REMOVE: "Remove",
    Action.OPEN: "Open",
    Action.SHOW: "Show in folder",
}

_ROW_ACTIONS = {
    JobState.QUEUED: (Action.PAUSE, Action.CANCEL),
    JobState.RUNNING: (Action.PAUSE, Action.CANCEL),
    JobState.PAUSED: (Action.RESUME, Action.CANCEL),
    JobState.FAILED: (Action.RETRY, Action.REMOVE),
    JobState.CANCELLED: (Action.RETRY, Action.REMOVE),
    JobState.DONE: (Action.OPEN, Action.SHOW),
}


@dataclass
class QueueRow:
    id: int
    spec: JobSpec
    state: JobState
    phase: str | None = None
    progress: float | None = None
    bytes: int | None = None
    total_bytes: int | None = None
    speed: float | None = None
    eta: float | None = None
    error: ErrorInfo | None = None
    files: tuple[str, ...] = ()
    retry_in: float | None = None  # waiting for an automatic retry

    @property
    def title(self) -> str:
        return self.spec.title

    @classmethod
    def from_record(cls, job: JobRecord) -> QueueRow:
        total = job.total_bytes
        if job.state is JobState.DONE:
            total = files_size(job.files) or None
        return cls(
            id=job.id,
            spec=job.spec,
            state=job.state,
            phase=job.phase,
            progress=job.progress,
            bytes=job.bytes,
            total_bytes=total,
            speed=job.speed,
            eta=job.eta,
            error=job.error,
            files=job.files,
        )


def files_size(files: Iterable[str]) -> int:
    """Bytes on disk across *files* (the last stream's size isn't the file's)."""
    total = 0
    for f in files:
        with contextlib.suppress(OSError):
            total += Path(f).stat().st_size
    return total


# --- what a row says -------------------------------------------------------------------


def choice_label(spec: JobSpec) -> str:
    """A short reminder of what was chosen: "Best", "720p", "Audio · MP3", plus a clip."""
    if spec.mode is DownloadMode.AUDIO_ONLY:
        out = spec.audio_output
        label = "Audio" if out is AudioOutput.ORIGINAL else f"Audio · {out.value.upper()}"
    else:
        label = f"{spec.max_resolution}p" if spec.max_resolution else "Best"
        if spec.mode is DownloadMode.VIDEO_ONLY:
            label += " · no sound"
    if spec.clip is not None:
        label += f" · {format_time(spec.clip.start)}–{format_time(spec.clip.end)}"
    if spec.playlist_title:
        label += f" · {spec.playlist_title}"
    return label


def job_fraction(row: QueueRow) -> float:
    """0..1 for the whole job, moving forward across phases (the video and the
    audio are downloaded one after the other, each from 0 to 100%)."""
    if row.state is JobState.DONE:
        return 1.0
    pct = max(0.0, min(100.0, row.progress or 0.0)) / 100
    phase = row.phase or ""
    two_parts = row.spec.mode is DownloadMode.VIDEO
    if phase == "downloading_video":
        return pct * (0.85 if two_parts else 0.95)
    if phase == "downloading_audio":
        return 0.85 + pct * 0.10 if two_parts else pct * 0.95
    if phase in ("merging", "converting", "embedding", "done"):
        return 0.95 + pct * 0.05
    return 0.0


def status_text(row: QueueRow) -> str:
    s = row.state
    if s is JobState.RUNNING and row.phase == "recording":
        # Live: no percentage; "eta" carries the time recorded so far.
        parts = ["Recording"]
        if row.eta is not None:
            parts.append(format_duration(row.eta))
        if row.bytes:
            parts.append(format_size(row.bytes))
        return " · ".join(parts)
    if s is JobState.RUNNING and row.phase == "waiting":
        # "eta" carries the seconds until the scheduled start, when YouTube says.
        if row.eta is not None and row.eta > 0:
            return f"Waiting for the stream to start · starts in {format_duration(row.eta)}"
        return "Waiting for the stream to start"
    if s is JobState.RUNNING:
        parts = [PHASE_LABEL.get(row.phase or "", "Starting")]
        if row.progress is not None and row.phase not in (None, "probing"):
            parts.append(f"{row.progress:.0f}%")
        if row.bytes and row.total_bytes:
            parts.append(f"{format_size(row.bytes)} of {format_size(row.total_bytes)}")
        if speed := format_speed(row.speed):
            parts.append(speed)
        if eta := format_eta(row.eta):
            parts.append(eta)
        return " · ".join(parts)
    if s is JobState.QUEUED:
        if row.retry_in is not None and row.error is not None:
            return f"Will try again soon · {row.error.title}"
        return "Waiting"
    if s is JobState.PAUSED:
        done = job_fraction(row)
        return f"Paused · {done:.0%}" if done else "Paused"
    if s is JobState.DONE:
        return f"Done · {format_size(row.total_bytes)}" if row.total_bytes else "Done"
    if s is JobState.FAILED:
        return row.error.title if row.error else "Failed"
    return "Cancelled"


def row_actions(state: JobState, phase: str | None = None) -> tuple[Action, ...]:
    if state is JobState.RUNNING and phase == "recording":
        return (Action.STOP, Action.CANCEL)
    return _ROW_ACTIONS[state]


def actions_for(rows: Iterable[QueueRow]) -> set[Action]:
    """Actions that apply to at least one of *rows* (for the right-click menu)."""
    found: set[Action] = set()
    for row in rows:
        found.update(row_actions(row.state, row.phase))
        if row.state is not JobState.DONE:
            found.add(Action.REMOVE)
    return found


@dataclass(frozen=True)
class Overall:
    running: int
    queued: int  # waiting to start
    paused: int
    failed: int
    fraction: float | None  # None when nothing is active

    @property
    def active(self) -> bool:
        return self.running + self.queued > 0


def overall(rows: Sequence[QueueRow]) -> Overall:
    """Progress across the current batch: every unfinished job plus the jobs
    finished alongside them (done counts as 1). Nothing unfinished: no batch."""
    running = sum(r.state is JobState.RUNNING for r in rows)
    queued = sum(r.state is JobState.QUEUED for r in rows)
    paused = sum(r.state is JobState.PAUSED for r in rows)
    failed = sum(r.state is JobState.FAILED for r in rows)
    batch = [r for r in rows if r.state not in (JobState.CANCELLED, JobState.FAILED)]
    unfinished = [r for r in batch if r.state not in FINISHED]
    fraction = None
    if unfinished:
        fraction = sum(job_fraction(r) for r in batch) / len(batch)
    return Overall(running, queued, paused, failed, fraction)


# --- bridge -----------------------------------------------------------------------------


class QueueBridge(QObject):
    """Pass ``bridge.post`` as the scheduler's listener; connect ``event``."""

    event = Signal(int, str, dict)

    def post(self, job_id: int, kind: str, data: dict[str, Any]) -> None:
        self.event.emit(job_id, kind, dict(data))  # queued to the UI thread


# --- model ------------------------------------------------------------------------------


class QueueModel(QAbstractTableModel):
    rows_reordered = Signal(list)  # job ids in the new order (from a drag)
    totals_changed = Signal(object)  # Overall

    def __init__(self, store: Store, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.rows: list[QueueRow] = []
        self._index: dict[int, int] = {}

    # --- loading and events -----------------------------------------------------------

    def reload(self) -> None:
        self.beginResetModel()
        self.rows = [QueueRow.from_record(j) for j in self.store.jobs()]
        self._reindex()
        self.endResetModel()
        self._totals()

    def _reindex(self) -> None:
        self._index = {r.id: i for i, r in enumerate(self.rows)}

    def row_of(self, job_id: int) -> int | None:
        return self._index.get(job_id)

    def get(self, job_id: int) -> QueueRow | None:
        i = self._index.get(job_id)
        return None if i is None else self.rows[i]

    def apply(self, job_id: int, kind: str, data: dict[str, Any]) -> None:
        """One scheduler event (see scheduler.Listener)."""
        if kind not in ("state", "progress"):
            return
        i = self._index.get(job_id)
        if i is None:
            if kind == "state":
                self._insert(job_id)
            return
        row = self.rows[i]
        if kind == "state":
            state = JobState(data["state"])
            error = data.get("error")
            if isinstance(error, dict):
                error = ErrorInfo.from_dict(error)
            row.state = state
            row.error = error
            row.retry_in = data.get("retry_in")
            if state is JobState.QUEUED and row.retry_in is None:
                row.phase = row.progress = None
            if state in FINISHED or state is JobState.PAUSED:
                row.speed = row.eta = None
            if state is JobState.DONE:
                job = self.store.get_job(job_id)
                if job is not None:
                    row.files = job.files
                row.total_bytes = files_size(row.files) or None
        else:
            for key in ("phase", "progress", "bytes", "total_bytes", "speed", "eta"):
                if key in data:
                    setattr(row, key, data[key])
            row.retry_in = None
        self._changed(i)
        self._totals()

    def _insert(self, job_id: int) -> None:
        job = self.store.get_job(job_id)
        if job is None:
            return
        positions = {j.id: j.position for j in self.store.jobs()}
        before = len(self.rows)
        for n, r in enumerate(self.rows):
            if positions.get(r.id, float("inf")) > job.position:
                before = n
                break
        self.beginInsertRows(QModelIndex(), before, before)
        self.rows.insert(before, QueueRow.from_record(job))
        self._reindex()
        self.endInsertRows()
        self._totals()

    def drop_ids(self, job_ids: Iterable[int]) -> None:
        gone = set(job_ids)
        for i in sorted((self._index[j] for j in gone if j in self._index), reverse=True):
            self.beginRemoveRows(QModelIndex(), i, i)
            del self.rows[i]
            self.endRemoveRows()
        self._reindex()
        self._totals()

    def drop_finished(self) -> None:
        self.drop_ids([r.id for r in self.rows if r.state in FINISHED])

    def _changed(self, i: int) -> None:
        self.dataChanged.emit(self.index(i, 0), self.index(i, self.columnCount() - 1))

    def _totals(self) -> None:
        self.totals_changed.emit(overall(self.rows))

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
                return row.title
            if col == COL_STATUS:
                return status_text(row)
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_TITLE:
                return f"{row.title}\n{choice_label(row.spec)}\n{row.spec.url}"
            if col == COL_STATUS and row.error is not None:
                return f"{row.error.title}\n{row.error.explanation}"
        if role == Qt.ItemDataRole.AccessibleTextRole:
            return f"{row.title}: {status_text(row)}" if col == COL_TITLE else None
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        base = super().flags(index)
        if not index.isValid():
            return base | Qt.ItemFlag.ItemIsDropEnabled  # drop between rows
        return base | Qt.ItemFlag.ItemIsDragEnabled

    # --- drag to reorder ------------------------------------------------------------------

    def supportedDropActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def supportedDragActions(self) -> Qt.DropAction:
        return Qt.DropAction.MoveAction

    def mimeTypes(self) -> list[str]:
        return [MIME]

    def mimeData(self, indexes: Sequence[QModelIndex]) -> QMimeData:
        rows = sorted({i.row() for i in indexes if i.isValid()})
        ids = ",".join(str(self.rows[r].id) for r in rows)
        mime = QMimeData()
        mime.setData(MIME, QByteArray(ids.encode("ascii")))
        return mime

    def dropMimeData(
        self,
        data: QMimeData,
        action: Qt.DropAction,
        row: int,
        column: int,
        parent: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        if action is not Qt.DropAction.MoveAction or not data.hasFormat(MIME):
            return False
        raw = bytes(data.data(MIME).data()).decode("ascii")
        ids = [int(x) for x in raw.split(",") if x]
        if row < 0:  # dropped on a row: insert before it; on empty space: at the end
            row = parent.row() if parent.isValid() else len(self.rows)
        self.move_ids(ids, row)
        return False  # we moved the rows ourselves; Qt mustn't remove the originals

    def move_ids(self, ids: Sequence[int], before_row: int) -> None:
        """Move *ids* (kept in their current order) in front of *before_row*."""
        moving = [r for r in self.rows if r.id in set(ids)]
        if not moving:
            return
        anchor = self.rows[before_row].id if before_row < len(self.rows) else None
        while anchor is not None and anchor in set(ids):
            nxt = self._index[anchor] + 1
            anchor = self.rows[nxt].id if nxt < len(self.rows) else None
        rest = [r for r in self.rows if r.id not in set(ids)]
        at = len(rest) if anchor is None else next(i for i, r in enumerate(rest) if r.id == anchor)
        new = rest[:at] + moving + rest[at:]
        if [r.id for r in new] == [r.id for r in self.rows]:
            return
        self.layoutAboutToBeChanged.emit()
        old = self.persistentIndexList()
        old_ids = [(p, self.rows[p.row()].id) for p in old]
        self.rows = new
        self._reindex()
        for p, jid in old_ids:
            self.changePersistentIndex(p, self.index(self._index[jid], p.column()))
        self.layoutChanged.emit()
        self.rows_reordered.emit([r.id for r in self.rows])


__all__ = [
    "ACTION_LABEL",
    "Action",
    "Overall",
    "QueueBridge",
    "QueueModel",
    "QueueRow",
    "actions_for",
    "choice_label",
    "job_fraction",
    "overall",
    "row_actions",
    "status_text",
]
