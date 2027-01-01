"""Writes the history of every job, and never fails the job it records.

A job asks :func:`get_recorder` for a run, hands the :class:`RunHandle` to its
worker, and reports each outcome as it happens. Any thread may use a handle:
every statement runs under the store's one lock.

The first write that fails ends the history for the process, with one warning.
Every handle then does nothing, so a full disk costs a job neither an error nor
a retry per item, and :attr:`Recorder.available` tells the page.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol, TypeVar

from app.activity import store
from app.activity.masking import mask
from app.config import ACTIVITY_STORE, settings, store_dir

operator_logger = logging.getLogger("uvicorn.error")

RunKind = Literal[
    "import",
    "sweep",
    "inbox",
    "review",
    "lyrics",
    "artist_art",
    "reorganize",
    "disk_sync",
    "plex_sync",
    "connection",
]
Trigger = Literal["manual", "automatic"]
ItemKind = Literal["album", "track", "artist", "folder", "connection"]
ResultClass = Literal["ok", "attention", "failed"]
RunOutcome = Literal["done", "failed", "stopped", "interrupted"]

RETENTION_DAYS: Final = 90
#: Items kept over all runs. Past it the oldest finished runs go, each whole.
MAX_ITEMS: Final = 200_000
#: Items one run may list, so one huge job cannot fill the store by itself.
MAX_ITEMS_PER_RUN: Final = 20_000
MAX_TEXT_LENGTH: Final = 500

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND: Final = timedelta(microseconds=1)

#: What a write can raise. ``OverflowError`` is the binding's own, for an integer
#: past 64 bits, and is no ``sqlite3.Error``.
_WRITE_FAILED: Final = (sqlite3.Error, OSError, OverflowError)

_T = TypeVar("_T")
_Row = dict[str, str | int | None]


class RunHandle(Protocol):
    """One run, as the job doing the work sees it. No method raises or retries."""

    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        """Record what happened to one thing. The same ``key`` again replaces it WHOLE."""

    def connection(self, service: str, detail: str) -> None:
        """Record that ``service`` did not answer: one row per service, counting."""

    def count(self, name: str, n: int = 1) -> None:
        """Add to a total for things the run does not list."""

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        """End the run. Only the first call counts; nothing is recorded after it."""


class _NullRun:
    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        return

    def connection(self, service: str, detail: str) -> None:
        return

    def count(self, name: str, n: int = 1) -> None:
        return

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        return


#: The run of work that is not recorded.
NULL_RUN: Final[RunHandle] = _NullRun()


class _Run:
    """A run in the store. ``_listed`` and ``_tallies`` are only touched under the lock."""

    def __init__(self, recorder: Recorder, run_id: int) -> None:
        self._recorder = recorder
        self._id = run_id
        self._listed = 0
        self._tallies: Counter[str] = Counter()

    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        row: _Row = {
            "run_id": self._id,
            "key": _key(key),
            "at": _micros(datetime.now(UTC)),
            "kind": kind,
            "label": _text(label),
            "result": result,
            "status": _text(status),
            "detail": None if detail is None else _text(detail),
            "album_id": album_id,
            "item_id": item_id,
            "last_at": None,
        }
        self._recorder._use(
            lambda conn: self._upsert(
                conn,
                row,
                "UPDATE item SET at = :at, kind = :kind, label = :label, result = :result,"
                " status = :status, detail = :detail, album_id = :album_id, item_id = :item_id"
                " WHERE run_id = :run_id AND key = :key",
            )
        )

    def connection(self, service: str, detail: str) -> None:
        now = _micros(datetime.now(UTC))
        row: _Row = {
            "run_id": self._id,
            "key": _key(f"conn:{service}"),
            "at": now,
            "kind": "connection",
            "label": _text(service),
            "result": "failed",
            "status": "connection_failed",
            "detail": _text(detail),
            "album_id": None,
            "item_id": None,
            "last_at": now,
        }
        self._recorder._use(
            lambda conn: self._upsert(
                conn,
                row,
                "UPDATE item SET hits = hits + 1, last_at = :last_at, detail = :detail"
                " WHERE run_id = :run_id AND key = :key",
            )
        )

    def count(self, name: str, n: int = 1) -> None:
        tally = _text(name)
        with store._LOCK:
            self._tallies[tally] += n

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        reason = None if error is None else _text(error)

        def write(conn: sqlite3.Connection) -> bool:
            if not _is_open(conn, self._id):
                return False
            now = _micros(datetime.now(UTC))
            _close(conn, self._id, outcome, finished_at=now, error=reason, tallies=self._tallies)
            return True

        if self._recorder._use(write):
            self._recorder.prune()

    def _upsert(self, conn: sqlite3.Connection, row: _Row, update: str) -> None:
        if not _is_open(conn, self._id) or conn.execute(update, row).rowcount:
            return
        if self._listed >= MAX_ITEMS_PER_RUN:
            conn.execute("UPDATE run SET unlisted = unlisted + 1 WHERE id = ?", (self._id,))
            # Not listed, but still part of the run's totals.
            self._tallies[str(row["status"])] += 1
            return
        conn.execute(
            "INSERT INTO item (run_id, key, at, kind, label, result, status, detail,"
            " album_id, item_id, last_at)"
            " VALUES (:run_id, :key, :at, :kind, :label, :result, :status, :detail,"
            " :album_id, :item_id, :last_at)",
            row,
        )
        self._listed += 1


class Recorder:
    """The history in one activity folder. Use :func:`get_recorder`, not this."""

    def __init__(self, activity_dir: Path) -> None:
        self._activity_dir = activity_dir
        # None once a write failed, and from the start when the store did not
        # open (it logs that itself). Only changed under the store's lock.
        self._conn = store.open_store(activity_dir)
        self._last_run_id = 0

    @property
    def available(self) -> bool:
        return self._conn is not None

    def open_run(self, kind: RunKind, *, trigger: Trigger, subject: str) -> RunHandle:
        """Start a run. The caller must ``close`` it on every way out."""
        stored_subject = _text(subject)

        def write(conn: sqlite3.Connection) -> int:
            (newest,) = conn.execute("SELECT ifnull(max(id), 0) FROM run").fetchone()
            # SQLite gives a deleted run's id to the next one, and a handle on
            # the deleted run would then write into it.
            self._last_run_id = max(self._last_run_id, newest) + 1
            conn.execute(
                "INSERT INTO run (id, kind, trigger, subject, started_at) VALUES (?, ?, ?, ?, ?)",
                (self._last_run_id, kind, trigger, stored_subject, _micros(datetime.now(UTC))),
            )
            return self._last_run_id

        run_id = self._use(write)
        return NULL_RUN if run_id is None else _Run(self, run_id)

    def close_interrupted(self) -> int:
        """Close every run still open, and return how many. For boot, before any job."""

        def write(conn: sqlite3.Connection) -> int:
            # Ended when last heard from: the app may have been down for days.
            rows = conn.execute(
                "SELECT id, max(started_at, ifnull("
                "(SELECT max(ifnull(last_at, at)) FROM item WHERE run_id = run.id), 0))"
                " FROM run WHERE outcome IS NULL"
            ).fetchall()
            for run_id, last_heard in rows:
                _close(conn, run_id, "interrupted", finished_at=last_heard)
            return len(rows)

        return self._use(write) or 0

    def prune(self, *, now: datetime | None = None) -> None:
        """Delete the runs past the age limit, then the oldest past the size limit."""

        def write(conn: sqlite3.Connection) -> None:
            oldest_kept = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
            conn.execute("DELETE FROM run WHERE started_at < ?", (_micros(oldest_kept),))
            (items,) = conn.execute("SELECT count(*) FROM item").fetchone()
            if items <= MAX_ITEMS:
                return
            closed = conn.execute(
                "SELECT id FROM run WHERE outcome IS NOT NULL ORDER BY started_at, id"
            ).fetchall()
            for (run_id,) in closed:
                if items <= MAX_ITEMS:
                    return
                (held,) = conn.execute(
                    "SELECT count(*) FROM item WHERE run_id = ?", (run_id,)
                ).fetchone()
                conn.execute("DELETE FROM run WHERE id = ?", (run_id,))
                items -= held

        self._use(write)

    def stop(self) -> None:
        """Record nothing more, without a warning."""
        with store._LOCK:
            self._conn = None

    def _use(self, work: Callable[[sqlite3.Connection], _T]) -> _T | None:
        """Run ``work`` under the store's lock; None when it failed or there is no store."""
        with store._LOCK:
            if self._conn is None:
                return None
            try:
                return work(self._conn)
            except _WRITE_FAILED as exc:
                # Before the lock is released: a second thread waiting here must
                # find no store, not fail and warn again.
                self._conn = None
                failure = exc
        operator_logger.warning(
            "the activity history in %r could not be written (%r), so no more is kept"
            " until MusicDrop restarts. Check the folder's free space and permissions.",
            str(self._activity_dir),
            failure,
        )
        return None


def _is_open(conn: sqlite3.Connection, run_id: int) -> bool:
    """False once the run is closed or pruned. The caller holds the lock."""
    row = conn.execute("SELECT 1 FROM run WHERE id = ? AND outcome IS NULL", (run_id,)).fetchone()
    return row is not None


def _close(
    conn: sqlite3.Connection,
    run_id: int,
    outcome: RunOutcome,
    *,
    finished_at: int,
    error: str | None = None,
    tallies: Counter[str] | None = None,
) -> None:
    """Store how an open run ended, with its totals. The caller holds the lock."""
    counts = Counter(tallies)
    for status, n in conn.execute(
        "SELECT status, count(*) FROM item WHERE run_id = ? GROUP BY status", (run_id,)
    ):
        counts[status] += n
    conn.execute(
        "UPDATE run SET finished_at = ?, outcome = ?, error = ?, counts_json = ? WHERE id = ?",
        (finished_at, outcome, error, json.dumps(counts), run_id),
    )


def _text(value: str) -> str:
    """``value`` as it is stored. In this order: the masker knows whole values only."""
    return _storable(mask(value), "replace")[:MAX_TEXT_LENGTH]


def _key(value: str) -> str:
    """Like :func:`_text`, but two different keys stay different.

    A key can hold a folder's path: ``replace`` would spell two undecodable
    names alike, and a cut would join two that share a long beginning.
    """
    return _storable(mask(value), "backslashreplace")


def _storable(value: str, errors: Literal["replace", "backslashreplace"]) -> str:
    """SQLite takes UTF-8 only, and an undecodable file name holds lone surrogates."""
    return value.encode("utf-8", errors).decode()


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _MICROSECOND


_recorder: Recorder | None = None
_recorder_lock = threading.Lock()


def get_recorder() -> Recorder:
    """The process's recorder, built from the current settings on first use."""
    global _recorder
    with _recorder_lock:
        if _recorder is None:
            _recorder = Recorder(store_dir(settings, ACTIVITY_STORE, Path(settings.beets_dir)))
        return _recorder


def reset_recorder() -> None:
    """Drop the recorder: its handles go quiet and the next call builds a new one."""
    global _recorder
    with _recorder_lock:
        if _recorder is not None:
            _recorder.stop()
        _recorder = None
