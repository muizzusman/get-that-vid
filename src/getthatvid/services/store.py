"""The queue and history database (sweep_01.md M2.1, D9).

SQLite is the source of truth: the UI shows what's in here, so closing or
crashing the app loses nothing.

* **WAL mode**, so the UI can read while a download writes progress.
* **One writer thread.** Every write is a function queued to it and runs in
  its own transaction; callers get a ``Future`` (``.result()`` to wait).
  Progress updates are fire-and-forget and coalesced: if ten arrive while the
  writer is busy, only the newest per job is written.
* **Reads** use one connection per calling thread.
* **Schema version** in ``PRAGMA user_version``; ``MIGRATIONS[n]`` upgrades
  version n to n+1. A database from a newer app version is refused, never
  modified. A file that isn't a database is set aside as
  ``getthatvid.db.corrupt-<timestamp>`` and a fresh one is created.

No Qt here.
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, TypeVar

from getthatvid.core.errors import ErrorInfo
from getthatvid.core.filenames import OutputName
from getthatvid.core.jobspec import JobSpec

log = logging.getLogger(__name__)
T = TypeVar("T")


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINISHED = frozenset({JobState.DONE, JobState.FAILED, JobState.CANCELLED})


class StoreError(Exception):
    """The database can't be used (e.g. it was made by a newer app version)."""


# --- schema ----------------------------------------------------------------------------

_V1 = [
    """
CREATE TABLE jobs (
    id              INTEGER PRIMARY KEY,
    video_id        TEXT    NOT NULL,
    title           TEXT    NOT NULL,
    spec            TEXT    NOT NULL,          -- JobSpec JSON
    state           TEXT    NOT NULL,
    position        REAL    NOT NULL,          -- queue order (floats allow inserts between)
    phase           TEXT,
    progress        REAL,                      -- percent within the phase
    bytes           INTEGER,
    total_bytes     INTEGER,
    speed           REAL,
    eta             REAL,
    output_folder   TEXT,
    output_relative TEXT,                      -- JSON list of path parts
    output_ext      TEXT,
    files           TEXT    NOT NULL DEFAULT '[]',  -- JSON list of finished files
    error           TEXT,                      -- ErrorInfo JSON
    attempts        INTEGER NOT NULL DEFAULT 0,
    playlist_id     TEXT,
    created_at      REAL    NOT NULL,
    updated_at      REAL    NOT NULL,
    started_at      REAL,
    finished_at     REAL
)""",
    "CREATE INDEX jobs_state_position ON jobs (state, position)",
    """
CREATE TABLE history (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER,
    video_id    TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    channel     TEXT,
    files       TEXT    NOT NULL DEFAULT '[]',
    size        INTEGER,
    spec        TEXT,
    finished_at REAL    NOT NULL
)""",
    "CREATE INDEX history_finished ON history (finished_at DESC)",
]


def _migrate_0_to_1(conn: sqlite3.Connection) -> None:
    # One statement at a time: executescript() would COMMIT the migration's
    # transaction before running.
    for statement in _V1:
        conn.execute(statement)


# MIGRATIONS[n] upgrades version n to n + 1. Append only; never edit old ones.
MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migrate_0_to_1]
SCHEMA_VERSION = len(MIGRATIONS)


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(
    conn: sqlite3.Connection,
    migrations: Sequence[Callable[[sqlite3.Connection], None]] = MIGRATIONS,
) -> int:
    """Bring the database up to ``len(migrations)``. Each step is its own
    transaction, so a failure leaves the last good version. Returns the version."""
    current = schema_version(conn)
    target = len(migrations)
    if current > target:
        raise StoreError(
            f"The queue database is from a newer version of the app (schema {current}, "
            f"this version understands {target}). Update the app to open it."
        )
    for version in range(current, target):
        log.info("Migrating database from schema %d to %d", version, version + 1)
        conn.execute("BEGIN IMMEDIATE")
        try:
            migrations[version](conn)
            conn.execute(f"PRAGMA user_version = {version + 1}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return target


# --- records ---------------------------------------------------------------------------


@dataclass(frozen=True)
class JobRecord:
    id: int
    spec: JobSpec
    state: JobState
    position: float
    phase: str | None = None
    progress: float | None = None
    bytes: int | None = None
    total_bytes: int | None = None
    speed: float | None = None
    eta: float | None = None
    output: OutputName | None = None
    files: tuple[str, ...] = ()
    error: ErrorInfo | None = None
    attempts: int = 0
    created_at: float = 0.0
    updated_at: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None

    @property
    def title(self) -> str:
        return self.spec.title

    @property
    def is_finished(self) -> bool:
        return self.state in FINISHED


@dataclass(frozen=True)
class HistoryEntry:
    id: int
    video_id: str
    title: str
    channel: str | None
    files: tuple[str, ...]
    size: int | None
    finished_at: float
    job_id: int | None = None
    spec: JobSpec | None = None


def _job_from_row(row: sqlite3.Row) -> JobRecord:
    output = None
    if row["output_folder"] is not None:
        output = OutputName(
            Path(row["output_folder"]), tuple(json.loads(row["output_relative"])), row["output_ext"]
        )
    return JobRecord(
        id=row["id"],
        spec=JobSpec.from_dict(json.loads(row["spec"])),
        state=JobState(row["state"]),
        position=row["position"],
        phase=row["phase"],
        progress=row["progress"],
        bytes=row["bytes"],
        total_bytes=row["total_bytes"],
        speed=row["speed"],
        eta=row["eta"],
        output=output,
        files=tuple(json.loads(row["files"])),
        error=ErrorInfo.from_dict(json.loads(row["error"])) if row["error"] else None,
        attempts=row["attempts"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


def _history_from_row(row: sqlite3.Row) -> HistoryEntry:
    return HistoryEntry(
        id=row["id"],
        job_id=row["job_id"],
        video_id=row["video_id"],
        title=row["title"],
        channel=row["channel"],
        files=tuple(json.loads(row["files"])),
        size=row["size"],
        finished_at=row["finished_at"],
        spec=JobSpec.from_dict(json.loads(row["spec"])) if row["spec"] else None,
    )


# --- connections -----------------------------------------------------------------------


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _quarantine(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = path.with_name(f"{path.name}.corrupt-{stamp}")
    path.replace(backup)
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        if side.exists():
            side.replace(backup.with_name(backup.name + suffix))
    return backup


def _open_writer(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = _connect(path)
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA quick_check").fetchone()
    except sqlite3.DatabaseError as exc:  # "file is not a database", malformed image
        with contextlib.suppress(Exception):
            conn.close()
        backup = _quarantine(path)
        log.warning("Queue database was unreadable (%s); kept it as %s", exc, backup.name)
        conn = _connect(path)
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")  # safe with WAL against app crashes
    migrate(conn)
    return conn


_STOP = object()


class Store:
    """The app's database. Create one per process; ``close()`` on exit."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._writer_conn = _open_writer(path)
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._pending_progress: dict[int, dict[str, Any]] = {}
        self._progress_lock = threading.Lock()
        self._local = threading.local()
        self._readers: list[sqlite3.Connection] = []
        self._readers_lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="store-writer", daemon=True)
        self._thread.start()

    # --- plumbing ---------------------------------------------------------------------

    def _run(self) -> None:
        conn = self._writer_conn
        while True:
            item = self._queue.get()
            if item is _STOP:
                break
            func, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                conn.execute("BEGIN IMMEDIATE")
                result = func(conn)
                conn.execute("COMMIT")
            except BaseException as exc:
                with contextlib.suppress(sqlite3.Error):
                    conn.execute("ROLLBACK")
                future.set_exception(exc)
            else:
                future.set_result(result)
        conn.close()

    def write(self, func: Callable[[sqlite3.Connection], T]) -> Future[T]:
        """Run ``func(conn)`` in one transaction on the writer thread."""
        if self._closed:
            raise StoreError("The store is closed")
        future: Future[T] = Future()
        self._queue.put((func, future))
        return future

    def _reader(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self.path)
            self._local.conn = conn
            with self._readers_lock:
                self._readers.append(conn)
        return conn

    def read(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self._reader().execute(sql, params).fetchall()

    def flush(self) -> None:
        """Wait until every write queued so far has been applied."""
        self.write(lambda conn: None).result()

    def close(self) -> None:
        if self._closed:
            return
        self.flush()
        self._closed = True
        self._queue.put(_STOP)
        self._thread.join(timeout=10)
        with self._readers_lock:
            for conn in self._readers:
                # (a connection made by a thread that has ended can't be closed here)
                with contextlib.suppress(sqlite3.ProgrammingError):
                    conn.close()
            self._readers.clear()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- jobs: writes -----------------------------------------------------------------

    def add_jobs(self, specs: Iterable[JobSpec], state: JobState = JobState.QUEUED) -> list[int]:
        """Append jobs to the end of the queue, in one transaction. Returns their ids."""
        specs = list(specs)

        def do(conn: sqlite3.Connection) -> list[int]:
            now = time.time()
            start = conn.execute("SELECT COALESCE(MAX(position), 0) FROM jobs").fetchone()[0]
            ids = []
            for i, spec in enumerate(specs, start=1):
                cur = conn.execute(
                    "INSERT INTO jobs (video_id, title, spec, state, position, playlist_id, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (spec.video_id, spec.title, json.dumps(spec.to_dict(), ensure_ascii=False),
                     state.value, start + i, spec.playlist_id, now, now),
                )  # fmt: skip
                ids.append(int(cur.lastrowid or 0))
            return ids

        return self.write(do).result()

    def add_job(self, spec: JobSpec, state: JobState = JobState.QUEUED) -> int:
        return self.add_jobs([spec], state)[0]

    def update_job(self, job_id: int, **fields: Any) -> None:
        """Set columns on a job and wait. Accepts ``state``, ``phase``, ``progress``,
        ``bytes``, ``total_bytes``, ``speed``, ``eta``, ``output`` (OutputName),
        ``files``, ``error`` (ErrorInfo or None), ``attempts``, ``started_at``,
        ``finished_at``, ``spec``."""
        columns = _encode(fields)

        def do(conn: sqlite3.Connection) -> None:
            _update(conn, job_id, columns)

        self.write(do).result()

    def set_state(
        self,
        job_id: int,
        state: JobState,
        *,
        error: ErrorInfo | None = None,
        files: Sequence[str] | None = None,
    ) -> None:
        """Change state, with the matching timestamps. Leaving FAILED clears the error."""
        now = time.time()
        fields: dict[str, Any] = {"state": state, "error": error}
        if state is JobState.RUNNING:
            fields["started_at"] = now
            fields["finished_at"] = None
        elif state in FINISHED:
            fields["finished_at"] = now
            fields["speed"] = fields["eta"] = None
        elif state in (JobState.QUEUED, JobState.PAUSED):
            fields["speed"] = fields["eta"] = None
        if files is not None:
            fields["files"] = list(files)
        self.update_job(job_id, **fields)

    def report_progress(self, job_id: int, **fields: Any) -> None:
        """Fire-and-forget progress (phase, progress, bytes, total_bytes, speed, eta).
        Coalesced: only the newest values per job are written."""
        with self._progress_lock:
            first = job_id not in self._pending_progress
            self._pending_progress.setdefault(job_id, {}).update(fields)
        if first:
            self.write(lambda conn: self._flush_progress(conn, job_id))

    def _flush_progress(self, conn: sqlite3.Connection, job_id: int) -> None:
        with self._progress_lock:
            fields = self._pending_progress.pop(job_id, None)
        if fields:
            # KeyError: the job was removed while its progress was waiting
            with contextlib.suppress(KeyError):
                _update(conn, job_id, _encode(fields))

    def move(self, job_id: int, *, before: int | None = None) -> None:
        """Move a job in front of ``before`` (or to the end when None)."""

        def do(conn: sqlite3.Connection) -> None:
            if before is None:
                pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM jobs").fetchone()[0]
            else:
                target = conn.execute(
                    "SELECT position FROM jobs WHERE id = ?", (before,)
                ).fetchone()
                if target is None:
                    raise KeyError(before)
                prev = conn.execute(
                    "SELECT MAX(position) FROM jobs WHERE position < ? AND id != ?",
                    (target[0], job_id),
                ).fetchone()[0]
                pos = (target[0] + (prev if prev is not None else target[0] - 1)) / 2
            _update(conn, job_id, {"position": pos})

        self.write(do).result()

    def reorder(self, job_ids: Sequence[int]) -> None:
        """Give these jobs positions 1..n in this order (drag-and-drop of many rows);
        jobs not listed keep their order after them."""

        def do(conn: sqlite3.Connection) -> None:
            rest = [
                r[0]
                for r in conn.execute("SELECT id FROM jobs ORDER BY position")
                if r[0] not in set(job_ids)
            ]
            conn.executemany(
                "UPDATE jobs SET position = ? WHERE id = ?",
                [(i, jid) for i, jid in enumerate([*job_ids, *rest], start=1)],
            )

        self.write(do).result()

    def delete_jobs(self, job_ids: Iterable[int]) -> None:
        ids = [(i,) for i in job_ids]
        self.write(lambda conn: conn.executemany("DELETE FROM jobs WHERE id = ?", ids)).result()

    def clear_finished(self) -> int:
        """Remove done, failed and cancelled jobs from the queue. Returns how many."""
        marks = ",".join("?" * len(FINISHED))
        return self.write(
            lambda conn: (
                conn.execute(
                    f"DELETE FROM jobs WHERE state IN ({marks})", [s.value for s in FINISHED]
                ).rowcount
            )
        ).result()

    def reset_interrupted(self) -> list[int]:
        """On startup: jobs left "running" by a crash or kill become "paused"."""

        def do(conn: sqlite3.Connection) -> list[int]:
            ids = [r[0] for r in conn.execute("SELECT id FROM jobs WHERE state = ?", ("running",))]
            conn.execute(
                "UPDATE jobs SET state = 'paused', speed = NULL, eta = NULL, updated_at = ? "
                "WHERE state = 'running'",
                (time.time(),),
            )
            return ids

        return self.write(do).result()

    # --- jobs: reads ------------------------------------------------------------------

    def get_job(self, job_id: int) -> JobRecord | None:
        rows = self.read("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return _job_from_row(rows[0]) if rows else None

    def jobs(self, states: Iterable[JobState] | None = None) -> list[JobRecord]:
        """Jobs in queue order, optionally only those in *states*."""
        if states is None:
            rows = self.read("SELECT * FROM jobs ORDER BY position")
        else:
            values = [JobState(s).value for s in states]
            marks = ",".join("?" * len(values))
            rows = self.read(
                f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY position", values
            )
        return [_job_from_row(r) for r in rows]

    def next_queued(self, limit: int = 1) -> list[JobRecord]:
        rows = self.read(
            "SELECT * FROM jobs WHERE state = 'queued' ORDER BY position LIMIT ?", (limit,)
        )
        return [_job_from_row(r) for r in rows]

    def counts(self) -> dict[JobState, int]:
        rows = self.read("SELECT state, COUNT(*) FROM jobs GROUP BY state")
        found = {JobState(r[0]): r[1] for r in rows}
        return {s: found.get(s, 0) for s in JobState}

    # --- history ----------------------------------------------------------------------

    def add_history(
        self,
        spec: JobSpec,
        files: Sequence[str],
        *,
        channel: str | None = None,
        size: int | None = None,
        job_id: int | None = None,
        finished_at: float | None = None,
    ) -> int:
        when = time.time() if finished_at is None else finished_at

        def do(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "INSERT INTO history (job_id, video_id, title, channel, files, size, spec, "
                "finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, spec.video_id, spec.title, channel,
                 json.dumps(list(files), ensure_ascii=False), size,
                 json.dumps(spec.to_dict(), ensure_ascii=False), when),
            )  # fmt: skip
            return int(cur.lastrowid or 0)

        return self.write(do).result()

    def complete_job(
        self,
        job_id: int,
        files: Sequence[str],
        *,
        channel: str | None = None,
        size: int | None = None,
    ) -> int:
        """Mark a job done and add its history entry in one transaction (M2.3),
        so a crash can't leave one without the other. Returns the entry id."""
        now = time.time()

        def do(conn: sqlite3.Connection) -> int:
            row = conn.execute("SELECT spec FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            _update(conn, job_id, _encode({
                "state": JobState.DONE, "files": list(files), "error": None, "phase": "done",
                "progress": 100.0, "speed": None, "eta": None, "finished_at": now,
            }))  # fmt: skip
            spec = JobSpec.from_dict(json.loads(row["spec"]))
            cur = conn.execute(
                "INSERT INTO history (job_id, video_id, title, channel, files, size, spec, "
                "finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, spec.video_id, spec.title, channel,
                 json.dumps(list(files), ensure_ascii=False), size, row["spec"], now),
            )  # fmt: skip
            return int(cur.lastrowid or 0)

        return self.write(do).result()

    def get_history(self, entry_id: int) -> HistoryEntry | None:
        rows = self.read("SELECT * FROM history WHERE id = ?", (entry_id,))
        return _history_from_row(rows[0]) if rows else None

    def history(self, *, search: str = "", limit: int = 200, offset: int = 0) -> list[HistoryEntry]:
        """Newest first; *search* matches title, channel or video ID."""
        if search.strip():
            like = f"%{search.strip()}%"
            rows = self.read(
                "SELECT * FROM history WHERE title LIKE ? OR channel LIKE ? OR video_id LIKE ? "
                "ORDER BY finished_at DESC, id DESC LIMIT ? OFFSET ?",
                (like, like, like, limit, offset),
            )
        else:
            rows = self.read(
                "SELECT * FROM history ORDER BY finished_at DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
        return [_history_from_row(r) for r in rows]

    def delete_history(self, entry_ids: Iterable[int]) -> None:
        ids = [(i,) for i in entry_ids]
        self.write(lambda conn: conn.executemany("DELETE FROM history WHERE id = ?", ids)).result()


# --- encoding helpers --------------------------------------------------------------------

_SIMPLE = frozenset(
    {"phase", "progress", "bytes", "total_bytes", "speed", "eta", "attempts", "started_at",
     "finished_at", "position"}
)  # fmt: skip


def _encode(fields: dict[str, Any]) -> dict[str, Any]:
    columns: dict[str, Any] = {}
    for key, value in fields.items():
        if key in _SIMPLE:
            columns[key] = value
        elif key == "state":
            columns["state"] = JobState(value).value
        elif key == "files":
            columns["files"] = json.dumps(list(value or []), ensure_ascii=False)
        elif key == "error":
            columns["error"] = (
                None if value is None else json.dumps(value.to_dict(), ensure_ascii=False)
            )
        elif key == "output":
            if value is None:
                columns.update(output_folder=None, output_relative=None, output_ext=None)
            else:
                columns.update(
                    output_folder=str(value.folder),
                    output_relative=json.dumps(list(value.relative), ensure_ascii=False),
                    output_ext=value.ext,
                )
        elif key == "spec":
            columns.update(spec=json.dumps(value.to_dict(), ensure_ascii=False), title=value.title)
        else:
            raise KeyError(f"Unknown job field: {key}")
    return columns


def _update(conn: sqlite3.Connection, job_id: int, columns: dict[str, Any]) -> None:
    if not columns:
        return
    columns = {**columns, "updated_at": time.time()}
    assignments = ", ".join(f"{name} = ?" for name in columns)
    cur = conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", [*columns.values(), job_id])
    if cur.rowcount == 0:
        raise KeyError(job_id)
